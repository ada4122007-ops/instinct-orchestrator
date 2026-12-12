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
    if (request.method === "POST") {
      const item = await request.json();
      if (item.kind === "directive") {
        const dup = directives.some((d) => d.mid === item.mid && d.target === item.target);
        if (dup) return Response.json({ ok: true, directives: directives.length });
        const next = directives.concat([item]).slice(-60);
        await this.state.storage.put("directives", next);
        return Response.json({ ok: true, directives: next.length });
      }
      const dup = msgs.some((m) => m.mid && item.mid && m.mid === item.mid && m.who === item.who);
      if (dup) return Response.json({ ok: true, count: msgs.length });
      const next = msgs.concat([item]).slice(-40);
      await this.state.storage.put("msgs", next);
      return Response.json({ ok: true, count: next.length });
    }
    return Response.json({ msgs: msgs, directives: directives });
  }
}

// Every word that can name an agent: its handle, its display name, its aliases and
// its bot username. "جيميناي" and "@Geminiagent001_bot" both point at gemini.
const NAMED = [];
for (const [handle, cfg] of Object.entries(AGENTS)) {
  for (const name of cfg.names || [handle]) {
    NAMED.push([String(name).toLowerCase(), handle]);
  }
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
    if (!msg || !msg.text) return ok();
    if (msg.from && msg.from.is_bot) return ok();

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
    let addressed;
    if (isPrivate) {
      addressed = true;
    } else if (anyMention) {
      addressed = mentions.includes(mine) || named.has(cfg.handle);
    } else {
      addressed = true;
    }
    if (!addressed) return ok();

    if (msg.from && msg.from.is_bot) {
      // Rule 3: one bot may reach another when the owner asked for it, and only by
      // naming it. A bot answering a bot's own message is a loop, not a conversation.
      const fromBot = msg.from.username && msg.from.username.toLowerCase();
      const repliedToBot = msg.reply_to_message && msg.reply_to_message.from &&
        msg.reply_to_message.from.is_bot === true;
      if (fromBot === mine || !mentioned || repliedToBot) return ok();
    }

    const task = text.replace(new RegExp("@" + mine, "ig"), " ").replace(/\s+/g, " ").trim();
    if (!task) return ok();

    const memory = await readMemory(env, msg.chat.id);
    const history = memory.msgs;
    // The owner's own words belong in the shared memory. Without them the room only
    // remembers answers, and "وأنت يا ChatGPT" arrives with no question in front of it.
    // Every bot's webhook gets the same message; the object keeps one copy per mid.
    if (!(msg.from && msg.from.is_bot)) {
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
      const found = cfg.search && env.TAVILY_API_KEY ? await search(env, task) : null;
      if (found) sources = found.sources;
      answer = await ask(env, cfg, {
        task: task,
        context: found ? found.context : "",
        history: history,
        directives: memory.directives,
        currentMid: msg.message_id,
      });
    } catch (e) {
      answer = "حصلت مشكلة في الموديل: " + String(e && e.message ? e.message : e).slice(0, 200);
    }
    const ms = Date.now() - started;
    // ?dry=1 answers the caller instead of the chat: it is how the path is measured
    // and checked without putting a word in anybody's Telegram.
    if (url.searchParams.get("dry") === "1") {
      if (url.searchParams.get("mem") === "1") {
        await remember(env, msg.chat.id, { who: cfg.handle, text: answer, ts: Date.now(), mid: msg.message_id });
      }
      return Response.json({ ok: true, agent: cfg.handle, ms: ms, answer: answer,
                             sources: sources, hist: (history || []).length,
                             sample: (history || []).slice(-4).map((m) => m.who + ": " + String(m.text || "").slice(0, 50)) });
    }
    await send(env, cfg, msg.chat.id, answer, msg.message_id);
    await remember(env, msg.chat.id, { who: cfg.handle, text: answer, ts: Date.now(), mid: msg.message_id });
    return ok();
  },
};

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
    if (Array.isArray(doc)) return { msgs: doc, directives: [] };
    return { msgs: doc.msgs || [], directives: doc.directives || [] };
  } catch (e) {
    return { msgs: [], directives: [] };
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
  "دي محادثة جروب: عبدالله صاحب الشغل، ومعاه انت وبوتات تانية بترد في نفس الجروب. " +
  "الرسايل اللي قبليها هي اللي اتقالت فعلًا بالترتيب، وكل رسالة مكتوب قبلها مين قالها.\n" +
  "- كمّل نفس الموضوع اللي بيتكلموا فيه. لو رسالته استكمال لسؤال سابق (زي «وأنت يا ChatGPT» " +
  "أو «طب وأنت؟» بعد ما حد سأل بوت تاني)، فجاوب على نفس السؤال عن نفسك انت، " +
  "وماتحولش الرد لتحية أو «أنا بخير».\n" +
  "- متكررش اللي بوت تاني قاله. زوّد اللي ناقص أو صحّح.\n" +
  "- ردك يكون على آخر رسالة من عبدالله بس، بجمل قصيرة، بالعربي المصري اللي بيكتب بيه.\n\n" +
  "## مثال على اللي مطلوب\n" +
  "عبدالله كتب «Gemini إيه وظيفتك؟» وGemini رد بإنه مساعد عام. بعدها كتب «وأنت يا ChatGPT». " +
  "الرد الصح هنا إن ChatGPT يقول وظيفته هو (الكتابة والتخطيط)، مش «أنا بخير». " +
  "ونفس الحكاية لو كتب «طب وأنت؟» بعد سؤال لبوت تاني: يجاوب على نفس السؤال.\n" +
  "استكمال زي «وأنت؟» أو «طب وأنت يا فلان» معناه: نفس السؤال اللي اتسأل قبلك، بس ليك انت.\n" +
  "- لو السؤال عنك انت (مين انت، وظيفتك، دورك)، جاوب من وصفك المكتوب فوق في أول التعليمات دي، " +
  "وماتنقلش وصف بوت تاني اتقال في المحادثة.";

function buildTurns(cfg, opts) {
  const rules = renderDirectives(opts.directives, cfg.handle);
  const turns = [{ role: "system", content: (cfg.soul || "") + ROOM_RULES + rules }];
  const recent = (opts.history || [])
    .filter((m) => !(m.who === "owner" && m.mid && opts.currentMid && m.mid === opts.currentMid))
    .slice(-24);
  let prevOwner = "";
  for (const m of recent) {
    const text = String(m.text || "").slice(0, 500).replace(/\s+/g, " ").trim();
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
    "جاوب على آخر رسالة في سياق اللي قبلها. لو هي استكمال لسؤال سابق، جاوب على نفس السؤال.";
  const last = folded.pop() || { role: "user", content: "" };
  return [head].concat(folded, [{ role: "user", content: last.content + "\n\n" + tail }]);
}

async function ask(env, cfg, opts) {
  const messages = buildTurns(cfg, opts);
  let out = null;
  for (const model of [cfg.model, cfg.fallbackModel].filter(Boolean)) {
    try {
      out = await env.AI.run(model, { messages });
    } catch (e) {
      out = { error: String(e && e.message ? e.message : e).slice(0, 200) };
      continue;
    }
    const text = pickText(out);
    if (text) return text;
  }
  const keys = out && typeof out === "object" ? Object.keys(out).join(",") : typeof out;
  return "مفيش رد من الموديل (المفاتيح: " + keys + ").";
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
