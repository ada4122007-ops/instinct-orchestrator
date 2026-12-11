"""What the room reads.

Every message this front sends is built here, so the wording of an acknowledgement,
a result and a refusal is one place, and a test can assert on it without a bot.
The rules the wording follows:

* say which agent answered, because a room with several agents is the point;
* say whether a verifier accepted it, because "completed" in this system means
  "something independent accepted it" and pretending otherwise would be a lie;
* never invent an answer for a failure: a failed task reports its failure kind;
* keep the agent's own text intact - it is quoted, not paraphrased.
"""
import json

MAX_QUOTE_CHARS = 12000


def _short(text, limit=MAX_QUOTE_CHARS):
    text = "" if text is None else str(text)
    if len(text) <= limit:
        return text
    return text[:limit].rstrip() + "\n\n[... اتقص لأن الرد أطول من الحد]"


def answer_text(output):
    """The answer inside a worker result, whatever shape the worker used."""
    if output is None:
        return ""
    if isinstance(output, str):
        return output
    if isinstance(output, dict):
        for key in ("answer", "text", "result", "output"):
            if key in output:
                return answer_text(output[key])
        return json.dumps(output, ensure_ascii=False, indent=2, sort_keys=True)
    if isinstance(output, list):
        return "\n".join(answer_text(x) for x in output)
    return str(output)


def verification_note(doc):
    v = (doc or {}).get("verification")
    if not isinstance(v, dict):
        return "⚠️ من غير تحقق مستقل"
    name = v.get("verifier") or v.get("name") or "?"
    passed = v.get("passed")
    if passed is True:
        return "✅ اتحقق (%s)" % name
    if passed is False:
        return "⚠️ التحقق مرفوض (%s)" % name
    return "⚠️ حالة التحقق غير واضحة (%s)" % name


# What the room is told when a task failed. One sentence per kind, in the owner's own
# language, saying what happened and what happens next.
FAILURE_LINES = {
    "quota": "الموديل مشغول دلوقتي والحصة خلصت، فهجرب تاني بعد شوية.",
    "retryable": "حصلت مشكلة مؤقتة وأنا بنفذ، فهجرب تاني بعد شوية.",
    "timeout": "الموديل اتأخر في الرد، فهجرب تاني بعد شوية.",
    "worker_crash": "الوكيل وقع وهو بينفذ، فهجرب تاني.",
    "worker_unavailable": "مفيش وكيل متاح ينفذ دلوقتي.",
    "heartbeat_lost": "الوكيل ساب المهمة في نصها، فهجرب تاني.",
    "lease_expired": "المهمة قعدت من غير وكيل وقت طويل، فهجرب تاني.",
    "malformed_output": "الرد رجع مش مفهوم، فهجرب تاني.",
    "verification_failed": "الرد محتاج مراجعة قبل ما أبعته على إنه خلص.",
    "verification_terminal": "الرد مرجّعش صح، ومش هبعته على إنه خلص.",
    "invalid_input": "الطلب مش واضح كفاية عشان ينفذ زي ما هو.",
    "cancelled": "المهمة اتلغت.",
    "retry_exhausted": "جربت أكتر من مرة ومنفعش، فهجرب تاني بعد شوية.",
    "internal_error": "حصلت مشكلة جوايا وأنا بنفذ، فهجرب تاني.",
}
FAILURE_DEFAULT = "المهمة فشلت، فهجرب تاني بعد شوية."


def failure_line(kind):
    """One plain sentence for a failure kind, in Arabic, never a raw error."""
    return FAILURE_LINES.get(str(kind or "").lower(), FAILURE_DEFAULT)


def render_result(agent, task_id, doc):
    """A finished task, as the room sees it."""
    doc = doc or {}
    status = str(doc.get("status") or "unknown")
    attempts = doc.get("attempts")
    head = "🤖 %s · %s" % (agent, task_id)
    if attempts:
        head += " · محاولة %s" % attempts
    if status == "completed":
        body = _short(answer_text(doc.get("output")))
        if not body.strip():
            body = "[الوكيل خلّص من غير نص]"
        return "%s\n%s\n\n%s" % (head, verification_note(doc), body)
    if status == "failed":
        kind = doc.get("failure_kind") or "unknown"
        # The room gets a plain sentence, never the provider's own English error: a
        # quota wall reads as "busy, I'll try again", not as an HTTP code. The exact
        # error stays in the log and in the task result for whoever needs it.
        return "%s\n❌ %s" % (head, failure_line(kind))
    return "%s\n⚠️ حالة غير معروفة: %s" % (head, status)


def render_rejected(agent, task_id, reason):
    return "🤖 %s · %s\n🚫 الخدمة رفضت المهمة: %s" % (agent, task_id, _short(reason, 800))


def render_timeout(agent, task_id, seconds):
    return ("🤖 %s · %s\n⌛ عدّت %d دقيقة والمهمة لسه ما خلصتش. سبتها في الطابور،"
            " وممكن تتابعها بـ/result %s" % (agent, task_id, int(seconds // 60), task_id))


def render_stall(agent, task_id):
    return "🤖 %s · %s\n⏳ لسه شغالة. هبعتلك أول ما يبقى فيه نتيجة." % (agent, task_id)


def render_ack(agent, task_id, prompt_preview=""):
    line = "📥 %s · %s" % (agent, task_id)
    if prompt_preview:
        line += "\n" + _short(prompt_preview.strip(), 200)
    return line + "\nهبعتلك الرد أول ما يخلص."


def render_confirm(agent, effect, prompt_preview):
    return ("⚠️ ده تغيير برّه المنظومة: %s على «%s»\n\nالمهمة: %s\n\n"
            "أأكّد؟ اكتب «نعم» أو «لا»." % (effect.get("kind"), effect.get("target"),
                                            _short(prompt_preview, 300)))


def render_status(info):
    s = info.get("service") or {}
    lines = ["service: %s" % ("شغال" if s.get("alive") else "واقف (%s)" % s.get("state")),
             "queue: %s" % info.get("queue_depth"),
             "completed: %s" % info.get("completed"),
             "failed: %s" % info.get("failed")]
    kinds = info.get("failure_kinds") or {}
    if kinds:
        lines.append("failure kinds: " + ", ".join("%s=%s" % kv for kv in sorted(kinds.items())))
    return "\n".join(lines)


def render_help(roster, addressed_only=True):
    lines = ["اكتب المهمة وهتتنفذ، أو وجّهها لوكيل بـ@.", ""]
    lines.append("الأمر: نص عادي = القائد يوزّع. @handle = الوكيل ده مباشرة.")
    lines.append("أوامر: /agents /status /result <id> /cancel <id> /id /help")
    lines.append("")
    lines.append(roster.describe())
    if addressed_only:
        lines.append("")
        lines.append("في الجروب: نادِ البوت أو اعمل reply على رسالته.")
    return "\n".join(lines)


def render_agents(roster):
    return roster.describe()


def render_leader_fallback(note):
    return "🧭 القائد مش قادر يوزّع المهمة (%s). بعتها للوكيل الافتراضي." % note

def render_solo_intro(agent):
    """The one-agent room: who this bot is and what it does, in a few lines.

    No leader, no @, no other agents: the owner is talking to this agent alone, so a
    greeting or /help must read as this agent introducing itself, not as a roster.
    """
    lines = ["%s — %s" % (agent.name, agent.description or "وكيل في المنظومة")]
    lines.append("")
    lines.append("اكتب المهمة على طول وهنفذها وأرد عليك هنا.")
    lines.append("أوامر: /status /id /queue /result <id> /cancel <id>")
    return "\n".join(lines)
