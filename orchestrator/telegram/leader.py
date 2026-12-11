"""The leader's one decision: answer, dispatch, or stage an action for approval.

The leader is not a second brain that does the work. It reads the message, picks
the agent whose description fits, and writes the prompt that agent will be given.
Everything it returns is checked here before it can cause anything:

* the action must be one of three words,
* the agent must be a handle already in the roster (a model cannot invent a
  teammate, and cannot promote itself),
* a dispatch needs a non-empty prompt, a reply needs non-empty text,
* an external effect (email, payment, publish, booking) is never executed from
  here: it is staged, and only the owner's explicit yes moves it on.

A model that answers with something unusable gets no second chance and no
guess: the message is dispatched to the default agent, and the reply says the
leader's own routing was not usable.
"""
import json
import re

EFFECT_KINDS = ("email", "payment", "publish", "booking")
ACTIONS = ("reply", "dispatch", "propose_effect")

MAX_REPLY_CHARS = 1500
MAX_PROMPT_CHARS = 6000
# The leader's own prompt carries the soul, the roster, the skills index and the
# message; the message is the part that gets shortened, never the rules above it.
LEADER_MAX_CHARS = 16000

_FENCE = re.compile(r"^```[A-Za-z0-9_-]*\n(.*)\n```$", re.S)


class Decision(object):
    __slots__ = ("action", "agent", "prompt", "reply", "effect", "note", "skill")

    def __init__(self, action, agent=None, prompt="", reply="", effect=None, note="",
                 skill=None):
        self.action = action
        self.agent = agent
        self.prompt = prompt
        self.reply = reply
        self.effect = effect
        self.note = note
        self.skill = skill

    def __repr__(self):
        return "<Decision %s agent=%s note=%r>" % (self.action, self.agent, self.note)


class LeaderError(ValueError):
    pass


def build_prompt(text, roster, leader_soul="", room_note="", skills=None,
                 max_chars=LEADER_MAX_CHARS):
    """The leader's instructions, rebuilt for every message.

    The soul file is the standing part (who it is, what it may do alone, what it
    must ask about); the roster is the current part (who is in the room today).
    """
    lines = []
    if leader_soul:
        lines.append(leader_soul.strip())
        lines.append("")
    lines.append("TEAM IN THIS ROOM")
    for agent in roster.agents.values():
        if agent.is_leader or not agent.enabled:
            continue
        lines.append("- @%s (%s): %s" % (agent.handle, agent.name,
                                         agent.description or "no description"))
    if skills is not None and len(skills):
        lines.append("")
        lines.append("TOOL SKILLS")
        lines.append(skills.describe())
        lines.append("Choose by the task, not by the order of this list: match what the owner"
                     " asked for to a tool's \"Use when\". When you dispatch, name the tool as"
                     ' "skill": "<id>" so the agent receives its rules with the task.')
        lines.append("A tool whose state is not ready is not available in this room. If the best"
                     " tool for the task is not ready, say in one line what it needs and either"
                     " dispatch the part this room can do or reply with what is missing - never"
                     " claim the tool did something.")
    if room_note:
        lines.append("")
        lines.append(room_note.strip())
    lines.append("")
    lines.append("Decide what to do with the owner's message.")
    lines.append("Reply with ONE JSON object and nothing else, in one of these shapes:")
    lines.append('  {"action": "reply", "reply": "<what to tell the owner>"}')
    lines.append('  {"action": "dispatch", "agent": "<handle>", "prompt": "<the task for that'
                 ' agent>", "skill": "<tool id, when a tool skill fits>"}')
    lines.append('  {"action": "propose_effect", "kind": "email|payment|publish|booking",'
                 ' "target": "<what it touches>", "prompt": "<the task>",'
                 ' "agent": "<handle>", "reply": "<what to tell the owner>"}')
    lines.append("Rules: dispatch when real work is needed; reply only for a question you can"
                 " answer yourself without doing the work; never propose an effect for anything"
                 " the owner has not asked for; the prompt must be self-contained, because the"
                 " agent does not see this conversation.")
    fixed = "\n".join(lines)
    # The message is what gets shortened if anything must be: the rules above it are
    # the reason the answer is usable at all.
    # A floor of 500 characters: a message too long for the budget is shortened rather
    # than dropped, and the rules above it are never the part that gets cut.
    room = max(500, int(max_chars) - len(fixed) - 64)
    return "%s\n\nOWNER'S MESSAGE\n%s" % (fixed, (text or "")[:room])


def parse_decision(raw, roster, default_agent=None, skills=None):
    """Interpret the leader's reply. Raises LeaderError with the reason it is unusable."""
    if not isinstance(raw, str) or not raw.strip():
        raise LeaderError("the leader returned nothing")
    text = raw.strip()
    m = _FENCE.match(text)
    if m:
        text = m.group(1).strip()
    try:
        doc = json.loads(text)
    except ValueError:
        # A reply that is prose is still a usable reply; it is not usable as a decision.
        raise LeaderError("the leader's answer was not JSON")
    if not isinstance(doc, dict):
        raise LeaderError("the leader's answer was not an object")
    action = str(doc.get("action") or "").strip().lower()
    if action not in ACTIONS:
        raise LeaderError("unknown action %r" % (action,))

    if action == "reply":
        reply = str(doc.get("reply") or "").strip()
        if not reply:
            raise LeaderError("an empty reply")
        return Decision("reply", reply=reply[:MAX_REPLY_CHARS])

    if action == "propose_effect":
        kind = str(doc.get("kind") or "").strip().lower()
        if kind not in EFFECT_KINDS:
            raise LeaderError("effect kind %r is not one of %s" % (kind, list(EFFECT_KINDS)))
        target = str(doc.get("target") or "").strip()
        if not target:
            raise LeaderError("an effect with no target")
        prompt = str(doc.get("prompt") or "").strip()
        if not prompt:
            raise LeaderError("an effect with no prompt")
        agent = _agent(doc.get("agent"), roster, default_agent)
        return Decision("propose_effect", agent=agent, prompt=prompt[:MAX_PROMPT_CHARS],
                        reply=str(doc.get("reply") or "").strip()[:MAX_REPLY_CHARS],
                        effect={"kind": kind, "target": target},
                        skill=_skill(doc.get("skill"), skills))

    agent = _agent(doc.get("agent"), roster, default_agent)
    prompt = str(doc.get("prompt") or "").strip()
    if not prompt:
        raise LeaderError("a dispatch with no prompt")
    return Decision("dispatch", agent=agent, prompt=prompt[:MAX_PROMPT_CHARS],
                    skill=_skill(doc.get("skill"), skills))


def _skill(value, skills):
    """The tool the leader named, when it names one that exists. Unknown is not an error.

    A skill the room does not have is dropped rather than invented: the task still goes
    to the agent, on the room's own rules.
    """
    if skills is None or not value:
        return None
    return skills.resolve(value)


def _agent(value, roster, default_agent):
    """The handle the work actually goes to.

    A model naming an agent that does not exist, or naming the leader itself, gets
    the default agent: the task still has a home, and the substitution is visible
    in the ack the room reads. It never invents a teammate.
    """
    handle = roster.resolve(value) if value else None
    if handle is None or (roster.get(handle) or roster.leader).is_leader:
        handle = default_agent
    agent = roster.get(handle)
    if agent is None or agent.is_leader:
        raise LeaderError("no usable agent %r" % (value,))
    if not agent.enabled or not getattr(agent, "served", True):
        raise LeaderError("%s is not connected" % agent.mention)
    return agent.handle


class Leader(object):
    """Decides, with a model when one is wired in and by default policy when not."""

    def __init__(self, roster, generate=None, *, default_agent=None, room_note="",
                 max_chars=LEADER_MAX_CHARS, skills=None):
        self.roster = roster
        self.skills = skills
        self._generate = generate
        self.default_agent = default_agent or _first_enabled(roster)
        self.room_note = room_note
        self.max_chars = max_chars
        self.last_error = None

    @property
    def has_model(self):
        return callable(self._generate)

    def decide(self, text, timeout=None):
        """Always returns a Decision. A failure is reported, never hidden."""
        text = (text or "").strip()
        if not text:
            return Decision("reply", reply="مفيش نص أبعت للوكيل. اكتب المهمة.")
        if not self.has_model:
            return self._fallback(text, "no leader model is wired in")
        soul = self.roster.leader.soul_text(getattr(self.roster, "base_dir", None))
        prompt = build_prompt(text, self.roster, soul, self.room_note, self.skills,
                              self.max_chars)
        try:
            raw = self._generate(prompt)
        except Exception as e:  # noqa: BLE001 - a model failure is a routing failure
            self.last_error = "%s: %s" % (type(e).__name__, str(e)[:200])
            return self._fallback(text, "the leader model failed")
        try:
            decision = parse_decision(raw, self.roster, self.default_agent, self.skills)
        except LeaderError as e:
            self.last_error = str(e)
            return self._fallback(text, str(e))
        self.last_error = None
        return decision

    def _fallback(self, text, why):
        agent = self.roster.get(self.default_agent)
        if agent is None or not agent.enabled or not getattr(agent, "served", True):
            return Decision("reply", reply="مفيش وكيل متوصل أستلم بيه المهمة دلوقتي.",
                            note=why)
        return Decision("dispatch", agent=agent.handle, prompt=text, note=why)


def _first_enabled(roster):
    for agent in roster.agents.values():
        if agent.enabled and getattr(agent, "served", True) and not agent.is_leader:
            return agent.handle
    return None
