"""Turn one Telegram update into the work it asks for.

Pure by design: no network, no clock, no stored state. Everything here is a
function of the update, the team roster and a couple of switches, so the whole
routing contract is testable without a bot, a token or a server.

The room this models is a team room: a leader that takes unaddressed work, and
specialist agents addressed by ``@handle``. Addressing is the routing signal,
which is why an unaddressed message in a group is not work - it is somebody
else's conversation.
"""
import re

# A mention is @handle not preceded by a word character (so an email address is
# not a mention) and followed by a boundary (so @gemini2 is not @gemini).
MENTION = re.compile(r"(?<![\w@/])@([A-Za-z0-9_]{2,32})\b")
COMMAND = re.compile(r"^/([A-Za-z][A-Za-z0-9_]{0,31})(?:@([A-Za-z0-9_]{2,32}))?(?:\s+(.*))?$", re.S)

MAX_TEXT_CHARS = 8000

# Commands the front answers itself. Anything else that looks like a command is
# passed to the leader as text, so an unknown slash word is never silently eaten.
COMMANDS = frozenset({
    "start", "help", "agents", "team", "status", "queue", "result", "cancel",
    "id", "whoami", "task", "confirm", "version",
})

# A bare confirmation word, and nothing else, is how a staged action is approved.
# Arabic first: this is the room's language.
CONFIRM_WORDS = frozenset({
    "نعم", "ايوه", "أيوه", "ايوة", "أيوة", "تمام", "اكد", "أكد", "تأكيد", "تاكيد",
    "موافق", "يلا", "yes", "y", "ok", "okay", "confirm", "approve",
})
DENY_WORDS = frozenset({
    "لا", "لأ", "لاء", "الغاء", "إلغاء", "الغي", "ألغي", "بلاش",
    "no", "n", "cancel", "stop", "abort",
})

KIND_COMMAND = "command"
KIND_AGENT = "agent"
KIND_FANOUT = "fanout"
KIND_LEADER = "leader"
KIND_CONFIRM = "confirm"
KIND_DENY = "deny"
KIND_IGNORE = "ignore"


class Incoming(object):
    """One message, flattened from the update envelope."""

    __slots__ = ("update_id", "chat_id", "chat_type", "message_id", "user_id",
                 "username", "text", "from_bot", "reply_to_message_id",
                 "reply_to_bot", "date", "thread_id")

    def __init__(self, update_id, chat_id, chat_type, message_id, user_id, username,
                 text, from_bot=False, reply_to_message_id=None, reply_to_bot=False,
                 date=None, thread_id=None):
        self.update_id = update_id
        self.chat_id = chat_id
        self.chat_type = chat_type
        self.message_id = message_id
        self.user_id = user_id
        self.username = username
        self.text = text
        self.from_bot = from_bot
        self.reply_to_message_id = reply_to_message_id
        self.reply_to_bot = reply_to_bot
        self.date = date
        # A forum topic: every message carries the id of the topic it was written in,
        # and the answer must go back to that same topic.
        self.thread_id = thread_id

    def __repr__(self):
        return "<Incoming %s chat=%s msg=%s user=%s>" % (
            self.update_id, self.chat_id, self.message_id, self.user_id)


class Route(object):
    """What to do with one message."""

    __slots__ = ("kind", "text", "agents", "command", "args", "reason", "incoming")

    def __init__(self, kind, incoming, text="", agents=(), command=None, args="", reason=""):
        self.kind = kind
        self.incoming = incoming
        self.text = text
        self.agents = list(agents)
        self.command = command
        self.args = args
        self.reason = reason

    def __repr__(self):
        return "<Route %s agents=%s reason=%r>" % (self.kind, self.agents, self.reason)


def _bot_id(message):
    """The bot's own identity, when the update carries it."""
    for key in ("reply_to_message", "message"):
        pass
    return None


def extract(update, bot_id=None, bot_username=None):
    """Flatten a Telegram update into an Incoming, or None if it carries no message.

    Edits are deliberately not work: acting on an edited message would either
    dispatch twice or silently replace a task already in flight.
    """
    if not isinstance(update, dict):
        return None
    msg = update.get("message")
    if not isinstance(msg, dict):
        return None
    chat = msg.get("chat") or {}
    sender = msg.get("from") or {}
    text = msg.get("text")
    if not isinstance(text, str):
        text = msg.get("caption") if isinstance(msg.get("caption"), str) else ""
    reply = msg.get("reply_to_message") or {}
    reply_sender = reply.get("from") or {}
    reply_to_bot = bool(
        (bot_id is not None and reply_sender.get("id") == bot_id)
        or (bot_username and str(reply_sender.get("username") or "").lower()
            == str(bot_username).lower()))
    return Incoming(
        update_id=update.get("update_id"),
        chat_id=chat.get("id"),
        chat_type=str(chat.get("type") or ""),
        message_id=msg.get("message_id"),
        user_id=sender.get("id"),
        username=str(sender.get("username") or ""),
        text=text,
        from_bot=bool(sender.get("is_bot")),
        reply_to_message_id=reply.get("message_id"),
        reply_to_bot=reply_to_bot,
        date=msg.get("date"),
        thread_id=msg.get("message_thread_id"),
    )


def _strip_mentions(text, keep=()):
    """Remove every @mention except the ones whose handle is in `keep`."""
    keep = {k.lower() for k in keep}

    def repl(m):
        token = m.group(1).lower()
        return m.group(0) if token in keep else " "

    return MENTION.sub(repl, text)


def _tidy(text):
    text = re.sub(r"[ \t]+", " ", text or "")
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _bare_word(text):
    return re.sub(r"[^\w\u0600-\u06FF]+", "", (text or "").strip().lower())


def is_confirm(text):
    return _bare_word(text) in {_bare_word(w) for w in CONFIRM_WORDS}


def is_deny(text):
    return _bare_word(text) in {_bare_word(w) for w in DENY_WORDS}


def route(incoming, roster, bot_username=None, addressed_only=True):
    """Decide what one message asks for.

    Order matters and is the contract:

    1. a bot is never obeyed (a bot that answers a bot is a loop),
    2. a command is a command,
    3. a bare yes/no answers whatever is staged,
    4. mentions name the agents,
    5. an unaddressed message goes to the leader only where the room is the
       conversation (a private chat, or a reply to the bot).
    """
    if incoming is None:
        return Route(KIND_IGNORE, None, reason="no message")
    if incoming.from_bot:
        return Route(KIND_IGNORE, incoming, reason="from a bot")
    text = (incoming.text or "").strip()
    if not text:
        return Route(KIND_IGNORE, incoming, reason="no text")
    if len(text) > MAX_TEXT_CHARS:
        text = text[:MAX_TEXT_CHARS]
        trimmed = True
    else:
        trimmed = False

    # 2. command
    m = COMMAND.match(text)
    if m and m.group(1).lower() in COMMANDS:
        name = m.group(1).lower()
        # /status@SomeOtherBot is not ours: a command addressed to another bot in
        # the room belongs to that bot.
        if m.group(2) and bot_username and m.group(2).lower() != bot_username.lower():
            return Route(KIND_IGNORE, incoming, reason="command for another bot")
        args = (m.group(3) or "").strip()
        if name in ("start", "help"):
            return Route(KIND_COMMAND, incoming, command="help", args=args)
        if name == "team":
            return Route(KIND_COMMAND, incoming, command="agents", args=args)
        if name == "whoami":
            return Route(KIND_COMMAND, incoming, command="id", args=args)
        if name == "confirm":
            return Route(KIND_CONFIRM, incoming, args=args)
        if name == "task":
            return _route_task(incoming, roster, bot_username, args, trimmed)
        return Route(KIND_COMMAND, incoming, command=name, args=args)

    # 3. a bare yes/no
    if is_confirm(text):
        return Route(KIND_CONFIRM, incoming, args="")
    if is_deny(text):
        return Route(KIND_DENY, incoming, args="")

    # 4. mentions
    mentioned = []
    for raw in MENTION.findall(text):
        handle = roster.resolve(raw)
        if handle and handle not in mentioned:
            mentioned.append(handle)
    own_mention = bool(bot_username) and any(
        raw.lower() == bot_username.lower() for raw in MENTION.findall(text))
    body = _tidy(_strip_mentions(text))
    leader_handle = roster.leader_handle
    mentioned = [h for h in mentioned if h != leader_handle]

    if len(mentioned) > 1:
        return Route(KIND_FANOUT, incoming, text=body, agents=mentioned)
    if len(mentioned) == 1:
        return Route(KIND_AGENT, incoming, text=body, agents=mentioned)

    # 5. the leader
    # A private chat is the conversation: there is no room around the message to be
    # addressed to, so a direct message does not need an @mention to reach the leader.
    # In a group the message has to say it is for the bot, or be a reply to it.
    private = (incoming.chat_type or "").lower() == "private"
    addressed = own_mention or incoming.reply_to_bot or private or not addressed_only
    if not addressed:
        return Route(KIND_IGNORE, incoming, text=body,
                     reason="not addressed: no @%s and no reply to the bot"
                            % (bot_username or "bot"))
    return Route(KIND_LEADER, incoming, text=body)


def _route_task(incoming, roster, bot_username, args, trimmed):
    """/task [@agent] text - an explicit dispatch that skips the leader's judgement."""
    mentioned = []
    for raw in MENTION.findall(args):
        handle = roster.resolve(raw)
        if handle and handle != roster.leader_handle and handle not in mentioned:
            mentioned.append(handle)
    body = _tidy(_strip_mentions(args))
    if not body:
        return Route(KIND_COMMAND, incoming, command="task_no_text", args="")
    if len(mentioned) > 1:
        return Route(KIND_FANOUT, incoming, text=body, agents=mentioned)
    if len(mentioned) == 1:
        return Route(KIND_AGENT, incoming, text=body, agents=mentioned)
    return Route(KIND_LEADER, incoming, text=body)
