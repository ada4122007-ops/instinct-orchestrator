// One Cloudflare Worker, one path per bot: /tg/<agent>/<secret>
//
// It answers in the second the message arrives, instead of waiting for a GitHub job:
// Telegram calls this URL, the Worker asks the model, and the answer goes back on the
// same call. The rules are the room's rules, kept here on purpose:
//   - a bot answers only when the owner addresses it: an @mention of its own username,
//     or a reply to one of its messages;
//   - a message from a bot is context, never a task;
//   - nothing is dispatched to another agent, ever.
//
// Nothing in this file can pay, publish or message anyone but the chat that asked.

import { AGENTS } from "./agents.generated.js";

const ok = () => new Response("ok");

// The group's shared memory. One object per chat, holding the last messages from
// everybody: every bot reads it before it answers, so it knows what the others said.
export class History {
  constructor(state) {
    this.state = state;
  }

  async fetch(request) {
    const msgs = (await this.state.storage.get("msgs")) || [];
    const directives = (await this.state.storage.get("directives")) || [];
    const joins = (await this.state.storage.get("joins")) || [];
    const pending = (await this.state.storage.get("pending")) || [];
    const b2b = (await this.state.storage.get("b2b")) || [];
    if (request.method === "DELETE") {
      const body = await request.json().catch(() => ({}));
      const drop = new Set((body.mids || []).map(String));
      const kept = msgs.filter((m) => !drop.has(String(m.mid)));
      await this.state.storage.put("msgs", kept);
      return Response.json({ ok: true, removed: msgs.length - kept.length, count: kept.length });
    }
    if (request.method === "POST") {
      const item = await request.json();
      if (item.kind === "directive") {
        const dup = directives.some((d) => d.mid === item.mid && d.target === item.target);
        if (dup) return Response.json({ ok: true, directives: directives.length });
        const next = directives.concat([item]).slice(-60);
        await this.state.storage.put("directives", next);
        return Response.json({ ok: true, directives: next.length });
      }
      if (item.kind === "b2b") {
        const cutoff = Date.now() - 15 * 60 * 1000;
        const next = b2b.concat([{ ts: item.ts || Date.now(), from: item.from || "" }])
          .filter((x) => x.ts >= cutoff).slice(-50);
        await this.state.storage.put("b2b", next);
        return Response.json({ ok: true, recent: next.length });
      }
      if (item.kind === "pending") {
        if (pending.some((q) => q.id === item.id)) return Response.json({ ok: true, pending: pending.length });
        const next = pending.concat([item]).slice(-50);
        await this.state.storage.put("pending", next);
        return Response.json({ ok: true, pending: next.length });
      }
      if (item.kind === "answer") {
        const found = pending.find((q) => q.id === item.id);
        const next = pending.filter((q) => q.id !== item.id);
        await this.state.storage.put("pending", next);
        return Response.json({ ok: true, item: found || null, pending: next.length });
      }
      if (item.kind === "join") {
        // Who just walked in, so "رحّبوا بالعضو الجديد" knows who it means even when the
        // owner does not name them.
        if (joins.some((j) => String(j.id) === String(item.id))) {
          return Response.json({ ok: true, joins: joins.length });
        }
        const next = joins.concat([item]).slice(-20);
        await this.state.storage.put("joins", next);
        return Response.json({ ok: true, joins: next.length });
      }
      const dup = msgs.some((m) => m.mid && item.mid && m.mid === item.mid && m.who === item.who);
      if (dup) return Response.json({ ok: true, count: msgs.length });
      const next = msgs.concat([item]).slice(-40);
      await this.state.storage.put("msgs", next);
      return Response.json({ ok: true, count: next.length });
    }
    return Response.json({ msgs: msgs, directives: directives, joins: joins, pending: pending, b2b: b2b });
  }
}

// Every word that can name an agent: its handle, its display name, its aliases and
// its bot username. "جيميناي" and "@Geminiagent001_bot" both point at gemini.
const BY_USERNAME = {};
const NAMED = [];
for (const [handle, cfg] of Object.entries(AGENTS)) {
  for (const name of cfg.names || [handle]) {
    NAMED.push([String(name).toLowerCase(), handle]);
  }
  if (cfg.username) BY_USERNAME[String(cfg.username).toLowerCase()] = handle;
}

// "رحّبوا بالعضو الجديد @Qwenagent007_bot" is not a message to Qwen: Qwen is what the
// room is being asked to welcome. Read as an ordinary mention it made Qwen the only
// answerer, and it made the greeting come from the member himself (owner's bug report,
// 2026-12-12 11:34). A welcome names one bot and asks the others to greet it.
const WELCOME_WORDS = /(رحّب|رحبوا|رحب|ترحيب|عضو جديد|عضو معانا|انضم|انضمت|ضيف جديد|welcome)/i;
const FAREWELL_WORDS = /(ودّع|ودعوا|وداع|باي|bye|الى اللقاء|إلى اللقاء)/i;
const THANKS_WORDS = /(شكرا|شكرًا|شكراً|متشكر|thanks|thank you)/i;

// The member a welcome or a farewell is about. Read as an ordinary mention, a greeting
// to a new member made that member answer for himself and made everybody else greet
// Abdallah instead (owner's bug report, 2026-12-12 11:34).
function mentionedAgent(mentions, named) {
  const handles = new Set();
  for (const u of mentions) {
    const h = BY_USERNAME[String(u).toLowerCase()];
    if (h) handles.add(h);
  }
  for (const h of named) handles.add(h);
  return handles.size === 1 ? [...handles][0] : "";
}

// "وأنت؟" / "طب وأنت؟" / "وانت يا ChatGPT؟" - a question that only makes sense as a
// continuation of the one before it.
function isFollowUp(text) {
  const t = String(text || "").replace(/[\s؟?!.،]+$/g, "").trim();
  if (!t) return false;
  if (/^(طب|طيب|و)?\s*(و?أنت|و?انت|و?انتو|و?أنتم)$/i.test(t)) return true;
  return t.split(/\s+/).length <= 4 && /(و?أنت|و?انت)\b/.test(t);
}

// The last person to join the room. A bot we know is named by its handle so it can stay
// out of its own welcome; a person is named by name and username so the greeting can
// address them.
function lastJoiner(joins, msgs) {
  const list = joins || [];
  if (list.length) {
    const j = list[list.length - 1];
    const handle = BY_USERNAME[String(j.username || "").toLowerCase()] || "";
    return { handle: handle, name: j.name || "", username: j.username || "" };
  }
  // Nothing recorded yet (a bot added before this code existed): the newest agent in the
  // room is the one whose first message is the most recent.
  const firstSeen = new Map();
  for (const m of msgs || []) {
    if (m.who && m.who !== "owner" && !firstSeen.has(m.who)) firstSeen.set(m.who, firstSeen.size);
  }
  if (!firstSeen.size) return null;
  const newest = [...firstSeen.entries()].sort((a, b) => b[1] - a[1])[0][0];
  const cfg = AGENTS[newest];
  return cfg ? { handle: newest, name: cfg.display || newest, username: cfg.username || "" } : null;
}

function situationOf(text, mentions, named) {
  const t = String(text || "");
  if (WELCOME_WORDS.test(t)) return { kind: "welcome", target: mentionedAgent(mentions, named) };
  if (FAREWELL_WORDS.test(t)) return { kind: "farewell", target: mentionedAgent(mentions, named) };
  if (THANKS_WORDS.test(t)) return { kind: "thanks", target: mentionedAgent(mentions, named) };
  return { kind: "talk", target: "" };
}

// Every @username in the message: from Telegram's own entities, and from the text
// itself, because a username typed by hand arrives as plain words.
function collectMentions(msg) {
  const found = new Set();
  const text = String(msg.text || "");
  for (const e of msg.entities || []) {
    if (e.type === "mention" && text.slice(e.offset, e.offset + e.length).startsWith("@")) {
      found.add(text.slice(e.offset + 1, e.offset + e.length).toLowerCase());
    }
    if (e.type === "text_mention" && e.user && e.user.username) {
      found.add(String(e.user.username).toLowerCase());
    }
  }
  const re = /@([A-Za-z0-9_]{3,32})/g;
  let m;
  while ((m = re.exec(text)) !== null) found.add(m[1].toLowerCase());
  return [...found];
}

function namedAgents(text) {
  const haystack = String(text || "").toLowerCase();
  const found = new Set();
  for (const [token, handle] of NAMED) {
    if (!token) continue;
    if (/^[a-z0-9_]+$/.test(token)) {
      const re = new RegExp("(^|[^a-z0-9_@])@?" + token + "([^a-z0-9_]|$)");
      if (re.test(haystack)) found.add(handle);
    } else if (haystack.includes(token)) {
      found.add(handle);
    }
  }
  return found;
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    const parts = url.pathname.split("/").filter(Boolean);
    if (parts.length < 3 || parts[0] !== "tg") {
      return new Response("not found", { status: 404 });
    }
    const [, agent, secret] = parts;
    if (agent === "_history") {
      // Read or clean the room's memory: a test that wrote into it must be able to
      // take its words back out. Same path secret as the bots.
      if (!env.WEBHOOK_SECRET || secret !== env.WEBHOOK_SECRET) {
        return new Response("forbidden", { status: 403 });
      }
      const chat = url.searchParams.get("chat");
      if (!chat) return new Response("need chat", { status: 400 });
      const stub = await historyStub(env, chat);
      if (!stub) return new Response("no memory", { status: 503 });
      const r = await stub.fetch("https://history/" + (request.method === "DELETE" ? "?drop=1" : ""), {
        method: request.method,
        headers: { "content-type": "application/json" },
        body: request.method === "DELETE" ? await request.text() : undefined,
      });
      return new Response(await r.text(), { headers: { "content-type": "application/json" } });
    }
    if (agent === "_health") {
      if (!env.WEBHOOK_SECRET || secret !== env.WEBHOOK_SECRET) {
        return new Response("forbidden", { status: 403 });
      }
      const tiny = [{ role: "user", content: "قل: تمام" }];
      const out = { workers_ai: "unknown", groq: "unknown", detail: {} };
      try {
        const r = await env.AI.run("@cf/openai/gpt-oss-120b", { messages: tiny, max_tokens: 16 });
        out.workers_ai = pickText(r) ? "ok" : "empty";
        if (!pickText(r)) out.detail.ai = JSON.stringify(r).slice(0, 200);
      } catch (e) {
        out.workers_ai = "fail";
        out.detail.ai = String(e && e.message ? e.message : e).slice(0, 200);
      }
      const g = await groq(env, tiny);
      out.groq = g ? "ok" : "fail";
      if (!g) out.detail.groq = "no answer";
      out.ok = out.workers_ai === "ok" || out.groq === "ok";
      return Response.json(out);
    }
    if (agent === "_muse") {
      // The bridge: what is waiting for a browser turn, and the answer coming back.
      if (!env.MUSE_BRIDGE_SECRET || secret !== env.MUSE_BRIDGE_SECRET) {
        return new Response("forbidden", { status: 403 });
      }
      const stub = await historyStub(env, BRIDGE_QUEUE);
      if (!stub) return new Response("no queue", { status: 503 });
      if (request.method === "GET") {
        const doc = await (await stub.fetch("https://history/", { method: "GET" })).json();
        return Response.json({ pending: doc.pending || [] });
      }
      let body = {};
      try { body = await request.json(); } catch (e) { return new Response("bad json", { status: 400 }); }
      const done = await (await stub.fetch("https://history/", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ kind: "answer", id: body.id }),
      })).json();
      const item = done.item;
      if (!item) return Response.json({ ok: false, reason: "not in the queue" });
      const text = String(body.text || "").slice(0, 4000);
      if (!text) return Response.json({ ok: false, reason: "empty answer" });
      const cfgMuse = AGENTS.muse;
      if (!cfgMuse) return Response.json({ ok: false, reason: "no muse agent" });
      try {
        await send(env, cfgMuse, item.chat, text, null);
      } catch (e) {
        return Response.json({ ok: false, reason: String(e && e.message ? e.message : e).slice(0, 120) });
      }
      return Response.json({ ok: true, sent: true, chat: item.chat });
    }
    const cfg = AGENTS[agent];
    if (!cfg) return new Response("unknown agent", { status: 404 });
    if (!env.WEBHOOK_SECRET || secret !== env.WEBHOOK_SECRET) {
      return new Response("forbidden", { status: 403 });
    }

    let update;
    try {
      update = await request.json();
    } catch (e) {
      return ok();
    }
    const msg = update.message || update.edited_message;
    if (msg && msg.new_chat_members && msg.new_chat_members.length) {
      for (const person of msg.new_chat_members) {
        await remember(env, msg.chat.id, {
          kind: "join", id: person.id, name: person.first_name || "",
          username: person.username || "", ts: Date.now(), mid: msg.message_id,
        });
      }
      return ok();
    }
    if (!msg || !msg.text) return ok();
    // A bot's message is not dropped here: the leader may take one that names it, and
    // every other bot ignores it in the routing block below.

    const mine = cfg.username.toLowerCase();
    const text = msg.text;
    const mentions = collectMentions(msg);
    const named = namedAgents(text);

    // The owner's routing rule (2026-12-12), applied to every bot:
    //   - a private chat is addressed to this bot;
    //   - a message that mentions any bot - by @username, by a username typed by
    //     hand, or by an agent's name in the text - is for that bot alone, and the
    //     "everybody answers" rule is off for it;
    //   - a message that mentions nobody is for everybody.
    const isPrivate = msg.chat && msg.chat.type === "private";
    const anyMention = mentions.length > 0 || named.size > 0;
    if (cfg.external) {
      // Muse runs its own follower on its own bot token. The Worker knows its name so a
      // welcome names the right member, but it never answers for Muse.
      return ok();
    }

    if (cfg.bridge) {
      // Muse has no API: the message is queued for a real muse.ai turn and answered from
      // there. The ack goes out in the same second so the room is never left hanging.
      const id = msg.chat.id + ":" + msg.message_id;
      await remember(env, BRIDGE_QUEUE, {
        kind: "pending", id: id, chat: msg.chat.id, mid: msg.message_id,
        text: task, who: "owner", ts: Date.now(),
      });
      const ack = "وصلتني، بفكر فيها وباجي بالجواب حالًا.";
      if (!isDry) {
        try { await send(env, cfg, msg.chat.id, ack, msg.message_id); } catch (e) { /* the queue still holds it */ }
      }
      return isDry ? Response.json({ ok: true, agent: cfg.handle, bridged: true, ack: ack, id: id })
                   : ok();
    }

    const memory = await readMemory(env, msg.chat.id);
    const lastSpeaker = [...(memory.msgs || [])].reverse()
      .find((m) => m.who && m.who !== "owner");
    const situation = situationOf(text, mentions, named);
    const newMember = situation.kind === "welcome" && !situation.target
      ? lastJoiner(memory.joins, memory.msgs) : null;
    if (newMember) situation.target = newMember.handle || "";
    let welcome = situation.target && (situation.kind === "welcome" || situation.kind === "farewell")
      ? situation.target : "";
    if (situation.kind === "welcome" && newMember && !newMember.handle) {
      // a person joined, not one of us: everybody greets them, nobody stays out
      welcome = "";
    }
    let addressed;
    if (isPrivate) {
      addressed = true;
    } else if (welcome) {
      // the member a welcome or farewell is about stays out of it; everybody else speaks
      addressed = cfg.handle !== welcome;
    } else if (anyMention) {
      addressed = mentions.includes(mine) || named.has(cfg.handle);
    } else if ((situation.kind === "farewell" || situation.kind === "thanks") && !situation.target) {
      // thanks or goodbye aimed at the whole room: seven identical replies is noise, so
      // one voice answers for the room and the rest stay out of it.
      addressed = cfg.handle === "leader";
    } else if (situation.kind === "thanks" && situation.target) {
      addressed = cfg.handle === situation.target;
    } else if (isFollowUp(text) && lastSpeaker && AGENTS[lastSpeaker.who]) {
      // "طب وأنت؟" with nobody named is aimed at whoever just answered, not at the room.
      addressed = cfg.handle === lastSpeaker.who;
    } else {
      addressed = true;
    }
    if (!addressed) return ok();

    if (msg.from && msg.from.is_bot) {
      // Rule 3: one bot may reach another when the owner asked for it, and only by
      // naming it. A bot answering a bot's own message is a loop, not a conversation.
      const fromBot = msg.from.username && msg.from.username.toLowerCase();
      if (fromBot === mine || !anyMention) return ok();
      // Only the leader takes work from another bot, and only inside a budget: at most
      // one turn every 20 seconds and six turns per topic in a quarter of an hour. The
      // owner can stop it for good with «اقفل التواصل بين البوتات».
      if (cfg.handle !== "leader") return ok();
      const stopped = (memory.directives || []).some((d) => /اقفل التواصل|وقف التواصل/.test(String(d.text || "")));
      if (stopped) return ok();
      const recent = (memory.b2b || []).filter((x) => x.ts > Date.now() - 15 * 60 * 1000);
      if (recent.length >= 6) return ok();
      const last = recent[recent.length - 1];
      if (last && Date.now() - last.ts < 20000) return ok();
      await remember(env, msg.chat.id, { kind: "b2b", ts: Date.now(), from: fromBot || "bot" });
    }

    const task = text.replace(new RegExp("@" + mine, "ig"), " ").replace(/\s+/g, " ").trim();
    if (!task) return ok();

    const history = memory.msgs;
    // The owner's own words belong in the shared memory. Without them the room only
    // remembers answers, and "وأنت يا ChatGPT" arrives with no question in front of it.
    // Every bot's webhook gets the same message; the object keeps one copy per mid.
    const isDry = url.searchParams.get("dry") === "1";
    const dryWrites = isDry && url.searchParams.get("mem") === "1";
    if (!(msg.from && msg.from.is_bot) && (!isDry || dryWrites)) {
      await remember(env, msg.chat.id, {
        who: "owner", text: text.slice(0, 600), ts: Date.now(), mid: msg.message_id,
      });
    }
    const directive = detectDirective(text, named);
    if (directive) await rememberDirective(env, msg.chat.id, directive);
    const started = Date.now();
    let answer;
    let sources = [];
    try {
      // A greeting is not a research question: searching it returned study-time advice.
      const greeting = situation.kind === "welcome" || situation.kind === "farewell";
      const found = cfg.search && env.TAVILY_API_KEY && !greeting ? await search(env, task) : null;
      if (found) sources = found.sources;
      answer = await ask(env, cfg, {
        task: task,
        context: found ? found.context : "",
        history: history,
        directives: memory.directives,
        currentMid: msg.message_id,
        situation: situation,
        newMemberName: newMember ? newMember.name : "",
        newMemberUsername: newMember ? newMember.username : "",
      });
    } catch (e) {
      console.log("answer failed", String(e && e.message ? e.message : e).slice(0, 200));
      answer = "معلش، حصلت مشكلة مؤقتة. جرّب تاني بعد شوية.";
    }
    const ms = Date.now() - started;
    if (!answer || !answer.trim()) {
      if (isDry) return Response.json({ ok: true, agent: cfg.handle, ms: ms, answer: "", silent: true });
      return ok();
    }
    // ?dry=1 answers the caller instead of the chat: it is how the path is measured
    // and checked without putting a word in anybody's Telegram.
    if (url.searchParams.get("dry") === "1") {
      if (url.searchParams.get("mem") === "1") {
        // ms travels with the answer: the room's memory is also how a real reply's
    // round-trip time can be reported without guessing.
    await remember(env, msg.chat.id, { who: cfg.handle, text: answer, ts: Date.now(), mid: msg.message_id, ms: ms });
      }
      return Response.json({ ok: true, agent: cfg.handle, ms: ms, answer: answer,
                             sources: sources, hist: (history || []).length,
                             sample: (history || []).slice(-4).map((m) => m.who + ": " + String(m.text || "").slice(0, 50)),
                             situation: situation.kind, welcome: welcome, quotes_owner: !welcome });
    }
    // Quoting the owner's message while greeting someone else reads as greeting him.
    await send(env, cfg, msg.chat.id, answer, welcome ? null : msg.message_id);
    await remember(env, msg.chat.id, { who: cfg.handle, text: answer, ts: Date.now(), mid: msg.message_id });
    return ok();
  },
};

// Requests waiting for a browser turn (Muse has no API: its answer comes from muse.ai
// driven in the cloud browser). One queue for every chat, so the bridge reads them all.
const BRIDGE_QUEUE = "__bridge__";

async function historyStub(env, chatId) {
  if (!env.HISTORY) return null;
  const id = env.HISTORY.idFromName(String(chatId));
  return env.HISTORY.get(id);
}

async function readMemory(env, chatId) {
  try {
    const stub = await historyStub(env, chatId);
    if (!stub) return { msgs: [], directives: [] };
    const r = await stub.fetch("https://history/", { method: "GET" });
    const doc = await r.json();
    if (Array.isArray(doc)) return { msgs: doc, directives: [], joins: [], b2b: [] };
    return { msgs: doc.msgs || [], directives: doc.directives || [], joins: doc.joins || [],
             b2b: doc.b2b || [] };
  } catch (e) {
    return { msgs: [], directives: [], joins: [], b2b: [] };
  }
}

async function rememberDirective(env, chatId, item) {
  try {
    const stub = await historyStub(env, chatId);
    if (!stub) return;
    await stub.fetch("https://history/", {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify(Object.assign({ kind: "directive" }, item)),
    });
  } catch (e) {
    /* a lost directive must not cost the answer */
  }
}

const DIRECTIVE = /من الآن|من دلوقتي|دايماً|دايمًا|دائماً|خليك|خلي ردودك|ردودك|ممنوع|لازم|قاعدة|اعتبرها|اتكلم|تكلم/;

function detectDirective(text, named) {
  if (!named || !named.size) return null;
  if (!DIRECTIVE.test(String(text || ""))) return null;
  const targets = [...named];
  return {
    text: String(text).slice(0, 600),
    target: targets.length === 1 ? targets[0] : "all",
    targets: targets,
    ts: Date.now(),
  };
}

function renderDirectives(directives, myHandle) {
  if (!directives || !directives.length) return "";
  const lines = directives.slice(-20).map((d) => {
    const who = d.target === "all" ? "كل البوتات" : d.target;
    const mine = d.target === "all" || d.target === myHandle;
    return "- (" + who + ") " + String(d.text || "").slice(0, 300).replace(/\s+/g, " ") +
      (mine ? "   <- ده توجيه ليك، التزم بيه" : "");
  });
  return "\n\nتوجيهات عبدالله الدائمة في الجروب (زي ما قالها، بالترتيب):\n" +
    lines.join("\n") +
    "\nالتزم بالتوجيهات اللي مكتوب جنبها إنها ليك، والباقي تعرفه كسياق.";
}

async function remember(env, chatId, item) {
  try {
    const stub = await historyStub(env, chatId);
    if (!stub) return;
    await stub.fetch("https://history/", {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify(item),
    });
  } catch (e) {
    /* history is a help, not a reason to fail the answer */
  }
}

// What the group said so far, oldest first, so a bot answers with the conversation in
// front of it - and knows what its teammates already covered.
function renderHistory(history) {
  if (!history || !history.length) return "";
  const lines = history.slice(-30).map((m) => {
    const who = m.who === "owner" ? "عبدالله" : m.who;
    return "- " + who + ": " + String(m.text || "").slice(0, 400).replace(/\s+/g, " ");
  });
  return "رسايل الجروب قبل كده (الأحدث في الآخر). اقراها كلها، وماتكررش فكرة حد قالها " +
    "قبلك — ضيف جديد أو صحّح:\n" + lines.join("\n");
}

// The room is a conversation, so the model gets a conversation: the owner's messages as
// his turns, the other agents' answers as theirs, and this message last. A single blob of
// context under one question let a model answer the last line only ("أنا بخير" to a
// follow-up question), which is exactly what went wrong on 2026-12-12.
const ROOM_RULES =
  "\n\n## الجروب\n" +
  "جروب فيه عبدالله (صاحب الشغل) وانت وبوتات تانية.\n" +
  "- اقرا اللي قبلك وكمّل نفس الموضوع؛ لو رسالته استكمال لسؤال سابق جاوب على نفس السؤال عن نفسك.\n" +
  "- متكررش كلام بوت تاني، ورد واحد بس، بجمل قصيرة، بالعربي المصري.\n" +
  "\n## افهم الموقف\n" +
  "- حدد مين موضوع الرسالة: اللي كتب مش بالضرورة هو اللي بيتكلموا عنه.\n" +
  "- حدد دورك: العضو الجديد ميرحبش بنفسه، واللي بيتكلموا عنه ميتكررش عليه الرد.\n" +
  "- الأوامر بنيّتها: «رحّبوا بفلان» = رحّب انت بفلان. «خلّوا فلان يعمل كذا» = فلان يعمل.\n" +
  "- لو الرسالة عن حد تالت: مفيش quote لرسالة عبدالله.\n" +
  "\n## المواقف\n" +
  "- ترحيب/توديع لعضو: سطر واحد باسمه ومنشن يوزرنيمه، بدون بحث ومصادر. العضو نفسه مايردّش.\n" +
  "- حد شكرك: «العفو». سؤال عام: سطر أو اتنين. أمر جماعي: رأيك انت بس.\n" +
  "- طلب مش واضح: سؤال واحد قصير، وممنوع «حاضر/هنعمل» على حاجة مش فاهمها.\n" +
  "- طلب من حد تاني يعمل حاجة: سيبها ليه.\n";

function buildTurns(cfg, opts) {
  const rules = renderDirectives(opts.directives, cfg.handle);
  const who = "اسمك في الجروب: " + (cfg.display || cfg.handle) +
    ". لو حد سأل مين انت أو إيه وظيفتك، جاوب باسمك ده ومن وصفك اللي تحت، " +
    "ومتنسبش نفسك لبوت تاني.\n\n";
  const turns = [{ role: "system", content: who + (cfg.soul || "") + ROOM_RULES + rules }];
  const recent = (opts.history || [])
    .filter((m) => !(m.who === "owner" && m.mid && opts.currentMid && m.mid === opts.currentMid))
    .slice(-8);
  let prevOwner = "";
  for (const m of recent) {
    const text = String(m.text || "").slice(0, 180).replace(/\s+/g, " ").trim();
    if (!text) continue;
    if (m.who === "owner") {
      prevOwner = text;
      turns.push({ role: "user", content: text });
    } else {
      turns.push({ role: "assistant", content: text });
    }
  }
  // Some chat models refuse two turns of the same role in a row: fold them together.
  const folded = [];
  for (const t of turns.slice(1)) {
    const last = folded[folded.length - 1];
    if (last && last.role === t.role) last.content += "\n" + t.content;
    else folded.push({ role: t.role, content: t.content });
  }
  if (folded.length && folded[folded.length - 1].role !== "user") {
    folded.push({ role: "user", content: "(مفيش رسالة جديدة)" });
  }
  const head = turns[0];
  const tail = (opts.context ? opts.context + "\n\n---\n\n" : "") +
    "آخر رسالة من عبدالله: «" + opts.task + "»\n" +
    (prevOwner ? "الرسالة اللي قبلها من عبدالله: «" + prevOwner.slice(0, 300) + "»\n" : "") +
    "جاوب على آخر رسالة في سياق اللي قبلها. لو هي استكمال لسؤال سابق، جاوب على نفس السؤال." +
    (opts.situation && opts.situation.kind === "welcome" && (opts.situation.target || opts.newMemberName)
      ? "\nالمطلوب هنا: سطر ترحيب قصير بالعضو الجديد «" + (opts.newMemberName || opts.situation.target) +
        (opts.newMemberUsername ? "» ومنشن @" + opts.newMemberUsername : "»") +
        "، من غير بحث ومن غير مصادر، ومش ترحيب بعبدالله."
      : "") +
    (opts.situation && opts.situation.kind === "farewell" && opts.situation.target
      ? "\nالمطلوب هنا: سطر توديع قصير للعضو «" + opts.situation.target +
        "»، من غير بحث ومن غير مصادر، ومش توديع لعبدالله."
      : "");
  const last = folded.pop() || { role: "user", content: "" };
  return [head].concat(folded, [{ role: "user", content: last.content + "\n\n" + tail }]);
}

// Workers AI has a daily free allocation, and a room of seven bots can spend it before
// the day is out: then every model call fails and the room goes silent. Groq answers the
// same chat turns, so it is the second leg, not a different agent.
async function groq(env, messages) {
  const key = env.GROQ_API_KEY;
  if (!key) return "";
  try {
    const r = await fetch("https://api.groq.com/openai/v1/chat/completions", {
      method: "POST",
      headers: { "content-type": "application/json", authorization: "Bearer " + key },
      body: JSON.stringify({
        model: env.GROQ_MODEL || "qwen/qwen3.8-27b",
        messages: messages,
        max_tokens: 900,
        temperature: 0.6,
      }),
    });
    if (r.status === 429) {
      await new Promise((res) => setTimeout(res, 1500));
      return groq(env, messages);
    }
    if (!r.ok) return "";
    const d = await r.json();
    const choice = d && d.choices && d.choices[0];
    const text = clean(choice && choice.message && choice.message.content);
    if (text) return text;
    // An empty completion happens; ask once more, plainly, before giving up on the turn.
    const retry = await fetch("https://api.groq.com/openai/v1/chat/completions", {
      method: "POST",
      headers: { "content-type": "application/json", authorization: "Bearer " + key },
      body: JSON.stringify({
        model: env.GROQ_MODEL || "qwen/qwen3.8-27b",
        messages: messages.concat([{ role: "user", content: "اكتب ردك دلوقتي في سطر أو سطرين." }]),
        max_tokens: 900,
        temperature: 0.8,
      }),
    });
    if (!retry.ok) return "";
    const d2 = await retry.json();
    const c2 = d2 && d2.choices && d2.choices[0];
    return clean(c2 && c2.message && c2.message.content);
  } catch (e) {
    return "";
  }
}

async function ask(env, cfg, opts) {
  const messages = buildTurns(cfg, opts);
  let out = null;
  for (const model of [cfg.model, cfg.fallbackModel].filter(Boolean)) {
    try {
      // gpt-oss spends its budget on its own reasoning field first: without an explicit
      // ceiling the visible answer came back as a single letter ("أ").
      out = await env.AI.run(model, { messages, max_tokens: 900 });
    } catch (e) {
      out = { error: String(e && e.message ? e.message : e).slice(0, 200) };
      continue;
    }
    const text = pickText(out);
    if (text) return text;
  }
  const alt = await groq(env, messages);
  if (alt) return alt;
  // No provider answered: stay silent. A filler line in the room is worse than nothing.
  console.log("model failed", JSON.stringify(out).slice(0, 300));
  return "";
}

// Workers AI does not answer every model with the same shape: a plain text model
// gives {response}, an OpenAI-compatible one gives {choices:[{message:{content}}]}.
// A chat model sometimes hands back its own control tokens ("<|start|>assistant",
// "<|channel|>") instead of an answer. Those are not words for a person: strip them,
// and treat what is left as nothing so the next model gets the turn.
function clean(text) {
  return String(text || "")
    // a model sometimes copies the transcript's speaker label into its answer
    .replace(/^\s*(?:\[[^\]]{1,20}\]|(?:رد|قال)\s+[^:\n]{1,20})\s*:\s*/i, "")
    .replace(/<\|[^|]*\|>/g, " ")
    .replace(/[ \t]+/g, " ")
    .replace(/\n{3,}/g, "\n\n")
    .trim();
}

function pickText(out) {
  if (!out) return "";
  if (typeof out === "string") return clean(out);
  const candidates = [
    out.response,
    out.text,
    out.choices && out.choices[0] && out.choices[0].message && out.choices[0].message.content,
    out.result && out.result.response,
  ];
  for (const c of candidates) {
    const text = clean(c);
    if (text) return text;
  }
  return "";
}

// A real search, so "sources" means pages that were actually opened. Tavily returns
// the pages it read and a short answer; only those URLs are offered to the model, and
// a failure here is said out loud rather than papered over with remembered facts.
async function search(env, task) {
  const key = env.TAVILY_API_KEY;
  if (!key) return { sources: [], context: "" };
  let doc;
  try {
    const r = await fetch("https://api.tavily.com/search", {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({
        api_key: key,
        query: task,
        search_depth: "basic",
        max_results: 5,
        include_answer: true,
      }),
    });
    if (!r.ok) throw new Error("search " + r.status);
    doc = await r.json();
  } catch (e) {
    return { sources: [], context: "SEARCH FAILED: " + String(e && e.message ? e.message : e).slice(0, 120) };
  }
  const results = (doc && doc.results) || [];
  const sources = results.map((x) => ({ title: x.title, url: x.url })).filter((x) => x.url);
  const lines = [];
  if (doc && doc.answer) lines.push("خلاصة البحث: " + doc.answer);
  for (const x of results) {
    lines.push("- " + (x.title || "") + " (" + x.url + "): " + String(x.content || "").slice(0, 500));
  }
  if (!lines.length) return { sources: [], context: "SEARCH RETURNED NOTHING." };
  return {
    sources: sources,
    context: ("نتائج بحث حقيقية، والمحتوى اللي تحتها هو اللي اتقرأ فعلًا. " +
              "عندك المعلومات هنا: ممنوع تقول إنك محتاج تتصفح أو تفتح أي لينك، " +
              "وممنوع تطلب إذن للبحث. اكتب الإجابة من المحتوى ده، وفي الآخر سطر " +
              "'المصادر:' بالروابط اللي استخدمتها من القايمة دي بس:\n" + lines.join("\n")),
  };
}

async function send(env, cfg, chatId, text, replyTo) {
  const token = env[cfg.tokenEnv];
  if (!token) throw new Error("no token for " + cfg.handle);
  const body = { chat_id: chatId, text: text.slice(0, 4000), disable_web_page_preview: true };
  if (replyTo) body.reply_to_message_id = replyTo;
  const r = await fetch(`https://api.telegram.org/bot${token}/sendMessage`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!r.ok) throw new Error("send failed: " + (await r.text()).slice(0, 200));
}
