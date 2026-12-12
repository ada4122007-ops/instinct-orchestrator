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
    const mentioned = text.toLowerCase().includes("@" + mine);
    const repliedTo =
      msg.reply_to_message &&
      msg.reply_to_message.from &&
      String(msg.reply_to_message.from.username || "").toLowerCase() === mine;
    // A private chat is already addressed to this bot: nobody writes there by accident.
    // In a group, the owner's rule (2026-12-12) is that a bot answers when he names it
    // or replies to it - except the leader, who answers anything in the group without
    // being named.
    const isPrivate = msg.chat && msg.chat.type === "private";
    const addressed = isPrivate || mentioned || repliedTo || cfg.alwaysAnswer === true;
    if (!addressed) return ok();

    const task = text.replace(new RegExp("@" + mine, "ig"), " ").replace(/\s+/g, " ").trim();
    if (!task) return ok();

    const started = Date.now();
    let answer;
    let sources = [];
    try {
      if (cfg.search && env.TAVILY_API_KEY) {
        const found = await search(env, task);
        sources = found.sources;
        answer = await ask(env, cfg, task, found.context);
      } else {
        answer = await ask(env, cfg, task);
      }
    } catch (e) {
      answer = "حصلت مشكلة في الموديل: " + String(e && e.message ? e.message : e).slice(0, 200);
    }
    const ms = Date.now() - started;
    // ?dry=1 answers the caller instead of the chat: it is how the path is measured
    // and checked without putting a word in anybody's Telegram.
    if (url.searchParams.get("dry") === "1") {
      return Response.json({ ok: true, agent: cfg.handle, ms: ms, answer: answer,
                             sources: sources });
    }
    await send(env, cfg, msg.chat.id, answer, msg.message_id);
    return ok();
  },
};

async function ask(env, cfg, task, context) {
  const messages = [
    { role: "system", content: cfg.soul || "" },
    { role: "user", content: context ? context + "\n\n---\n\nالسؤال:\n" + task : task },
  ];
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
    context: "نتائج بحث حقيقية اتقرأت دلوقتي. استخدم بس الروابط اللي هنا كمصادر:\n" + lines.join("\n"),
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
