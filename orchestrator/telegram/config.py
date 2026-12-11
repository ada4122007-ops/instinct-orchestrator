"""Read the front's own config, and refuse one that would misbehave quietly.

The config is deliberately small and every key is checked. The two keys that
matter most are the ones that decide who the front will listen to:
``allowed_chats`` (which rooms) and ``allowed_users`` (which people). Both are
enforced in ``bridge.handle_update`` before anything else happens, and a config
with no chat is refused at load: a bot that answers any room it is added to is a
bot that can be added to a room by someone else.
"""
import json
import os

KNOWN = frozenset({
    "base_dir", "queue", "http", "token_file", "token_env", "allowed_chats",
    "allowed_users", "addressed_only", "roster", "state_file", "poll_timeout",
    "max_pending", "task_timeout", "stall_notice", "send_interval", "default_agent",
    "leader", "redact_env", "log_file", "room_note", "token_guard", "skills_dir",
    "rooms", "context_messages", "agent_bots",
})

DEFAULTS = {
    "queue": "inbox",
    "token_env": "TELEGRAM_BOT_TOKEN",
    "allowed_users": [],
    "addressed_only": True,
    "poll_timeout": 25,
    "max_pending": 20,
    "task_timeout": 3600.0,
    "stall_notice": 120.0,
    "send_interval": 1.0,
    "default_agent": None,
    "leader": {"enabled": True, "model": None, "timeout": 30.0},
    "redact_env": [],
    "room_note": "",
    "skills_dir": "",
    "token_guard": {"enabled": True, "reserved_env": [], "reserved_files": [],
                    "lock_dir": "/tmp"},
    # handle -> bot username, so a leader bot can hand work to a teammate's own bot
    # by mentioning it in the shared group.
    "agent_bots": {},
}

HTTP_KNOWN = frozenset({"base_url", "token_env", "token_file", "timeout"})
GUARD_KNOWN = frozenset({"enabled", "reserved_env", "reserved_files", "lock_dir"})
LEADER_KNOWN = frozenset({"enabled", "model", "timeout", "gemini_model"})


class ConfigError(ValueError):
    pass


def _rooms(value):
    """One agent's own room: a (chat_id, topic) that belongs to a single agent.

    Shape: [{"chat_id": -100..., "thread_id": 42, "agent": "gemini", "allowed_users": [1]}]
    ``thread_id`` is the forum topic; leave it out for a whole chat. The team room is
    not listed here and keeps its leader, so an existing config keeps working.
    """
    if value is None:
        return []
    if not isinstance(value, list):
        raise ConfigError("rooms must be a list")
    out = []
    for item in value:
        if not isinstance(item, dict):
            raise ConfigError("every room must be an object")
        unknown = set(item) - {"chat_id", "thread_id", "agent", "allowed_users", "mode",
                               "leader"}
        if unknown:
            raise ConfigError("room has unknown keys: %s" % ", ".join(sorted(unknown)))
        if "chat_id" not in item or "agent" not in item:
            raise ConfigError("a room needs chat_id and agent")
        # A chat id is negative by design, so this cannot go through _number.
        chat_id = item["chat_id"]
        if isinstance(chat_id, bool) or not isinstance(chat_id, int):
            raise ConfigError("rooms.chat_id must be an integer")
        # chat_id 0 on a group room means "whichever group this bot is put in": the
        # shared group does not exist until someone creates it, and the front has to
        # be running to read its id out of the log. Only the owner can trigger it.
        if chat_id == 0 and _room_mode(item.get("mode")) != "group":
            raise ConfigError("rooms.chat_id 0 is only allowed for a group room")
        thread = item.get("thread_id")
        if thread is not None and (isinstance(thread, bool) or not isinstance(thread, int)):
            raise ConfigError("rooms.thread_id must be an integer")
        out.append({
            "chat_id": int(chat_id),
            "thread_id": int(thread) if thread is not None else None,
            "agent": str(item["agent"]).strip().lstrip("@").lower(),
            "mode": _room_mode(item.get("mode")),
            "leader": bool(item.get("leader")),
            "allowed_users": _int_list(item.get("allowed_users") or [], "rooms.allowed_users"),
        })
    return out


def _agent_bots(value):
    """handle -> that agent's own bot username, used to hand work over in a group."""
    if not value:
        return {}
    if not isinstance(value, dict):
        raise ConfigError("agent_bots must be an object of handle -> bot username")
    out = {}
    for handle, bot in value.items():
        if not isinstance(bot, str):
            raise ConfigError("agent_bots.%s must be a string" % handle)
        name = bot.strip().lstrip("@")
        if name:
            out[str(handle).strip().lower()] = name
    return out


def _room_mode(value):
    """solo: every message in the room is this agent's task. group: only the ones
    addressed to this bot (a mention of its username, or a reply to it)."""
    mode = (value or "solo")
    if mode not in ("solo", "group"):
        raise ConfigError("rooms.mode must be solo or group, got %r" % (mode,))
    return mode


def _int_list(value, where, allow_empty=True):
    if not isinstance(value, list):
        raise ConfigError("%s must be a list" % where)
    out = []
    for item in value:
        if isinstance(item, bool):
            raise ConfigError("%s must contain numbers, not booleans" % where)
        try:
            out.append(int(item))
        except (TypeError, ValueError):
            raise ConfigError("%s must contain numbers, got %r" % (where, item))
    if not out and not allow_empty:
        raise ConfigError("%s must not be empty" % where)
    return out


def _number(value, where, default):
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ConfigError("%s must be a number" % where)
    if value < 0:
        raise ConfigError("%s must be >= 0" % where)
    return float(value)


def load(path):
    try:
        with open(path, encoding="utf-8") as f:
            doc = json.load(f)
    except OSError as e:
        raise ConfigError("cannot read %s: %s" % (path, e))
    except ValueError as e:
        raise ConfigError("%s is not JSON: %s" % (path, e))
    if not isinstance(doc, dict):
        raise ConfigError("the config must be a JSON object")
    unknown = sorted(set(doc) - KNOWN)
    if unknown:
        raise ConfigError("unknown keys: %s" % ", ".join(unknown))
    cfg = dict(DEFAULTS)
    cfg.update({k: v for k, v in doc.items() if v is not None})
    # An explicit null is how a config says "no env fallback for this one": without
    # it, DEFAULTS.token_env would quietly read a token from the environment of
    # whoever started the process.
    for key in ("token_env",):
        if key in doc and doc[key] is None:
            cfg[key] = None
    base = os.path.dirname(os.path.abspath(path))

    def resolve(p):
        if not p:
            return p
        return p if os.path.isabs(p) else os.path.abspath(os.path.join(base, p))

    if cfg.get("base_dir"):
        cfg["base_dir"] = resolve(cfg["base_dir"])
    if cfg["queue"] not in ("inbox", "http"):
        raise ConfigError("queue must be 'inbox' or 'http'")
    if cfg["queue"] == "inbox" and not cfg.get("base_dir"):
        raise ConfigError("queue 'inbox' needs base_dir")
    if cfg["queue"] == "http":
        http = cfg.get("http")
        if not isinstance(http, dict):
            raise ConfigError("queue 'http' needs an http object")
        bad = sorted(set(http) - HTTP_KNOWN)
        if bad:
            raise ConfigError("http: unknown keys: %s" % ", ".join(bad))
        if not http.get("base_url"):
            raise ConfigError("http.base_url is required")
        if not (http.get("token_env") or http.get("token_file")):
            raise ConfigError("http needs token_env or token_file")
        cfg["http"] = {"base_url": http["base_url"],
                       "token_env": http.get("token_env"),
                       "token_file": resolve(http.get("token_file")),
                       "timeout": float(http.get("timeout") or 10.0)}
    cfg["allowed_chats"] = _int_list(cfg.get("allowed_chats"), "allowed_chats",
                                     allow_empty=False)
    cfg["allowed_users"] = _int_list(cfg.get("allowed_users"), "allowed_users")
    cfg["rooms"] = _rooms(cfg.get("rooms"))
    cfg["agent_bots"] = _agent_bots(cfg.get("agent_bots"))
    cfg["context_messages"] = int(_number(cfg.get("context_messages"), "context_messages", 15))
    cfg["addressed_only"] = bool(cfg["addressed_only"])
    cfg["poll_timeout"] = int(_number(cfg.get("poll_timeout"), "poll_timeout", 25))
    if not (1 <= cfg["poll_timeout"] <= 50):
        raise ConfigError("poll_timeout must be between 1 and 50 seconds")
    cfg["max_pending"] = int(_number(cfg.get("max_pending"), "max_pending", 20))
    if cfg["max_pending"] < 1:
        raise ConfigError("max_pending must be at least 1")
    cfg["task_timeout"] = _number(cfg.get("task_timeout"), "task_timeout", 3600.0)
    cfg["stall_notice"] = _number(cfg.get("stall_notice"), "stall_notice", 120.0)
    cfg["send_interval"] = _number(cfg.get("send_interval"), "send_interval", 1.0)
    if not cfg.get("roster"):
        raise ConfigError("roster is required: the room needs a team")
    cfg["roster"] = resolve(cfg["roster"])
    if not cfg.get("state_file"):
        if cfg.get("base_dir"):
            cfg["state_file"] = os.path.join(cfg["base_dir"], "telegram-state.json")
        else:
            raise ConfigError("state_file is required when queue is http")
    cfg["state_file"] = resolve(cfg["state_file"])
    cfg["token_file"] = resolve(cfg.get("token_file"))
    cfg["log_file"] = resolve(cfg.get("log_file"))
    if not (cfg.get("token_file") or cfg.get("token_env")):
        raise ConfigError("a bot token is required: token_file or token_env")
    leader = cfg.get("leader") or {}
    if not isinstance(leader, dict):
        raise ConfigError("leader must be an object")
    bad = sorted(set(leader) - LEADER_KNOWN)
    if bad:
        raise ConfigError("leader: unknown keys: %s" % ", ".join(bad))
    cfg["leader"] = {"enabled": bool(leader.get("enabled", True)),
                     "model": leader.get("model") or leader.get("gemini_model"),
                     "timeout": float(leader.get("timeout") or 30.0)}
    if not isinstance(cfg.get("redact_env"), list):
        raise ConfigError("redact_env must be a list of environment variable names")
    cfg["redact_env"] = [str(x) for x in cfg["redact_env"]]
    if not isinstance(cfg.get("room_note"), str):
        raise ConfigError("room_note must be a string")
    guard = cfg.get("token_guard") or {}
    if not isinstance(guard, dict):
        raise ConfigError("token_guard must be an object")
    bad = sorted(set(guard) - GUARD_KNOWN)
    if bad:
        raise ConfigError("token_guard: unknown keys: %s" % ", ".join(bad))
    for key in ("reserved_env", "reserved_files"):
        value = guard.get(key) or []
        if not isinstance(value, list) or not all(isinstance(v, str) and v for v in value):
            raise ConfigError("token_guard.%s must be a list of names" % key)
    # The guard exists to catch *another* process's token. A reserved name that is the
    # very source this config reads its own token from is not a conflict, it is the same
    # token, and refusing it would stop a correct setup: drop those two, nothing else.
    own_env = cfg.get("token_env")
    own_file = cfg.get("token_file")
    cfg["token_guard"] = {
        "enabled": bool(guard.get("enabled", True)),
        "reserved_env": [n for n in (guard.get("reserved_env") or []) if n != own_env],
        "reserved_files": [p for p in [resolve(x) for x in (guard.get("reserved_files") or [])]
                           if p != own_file],
        "lock_dir": resolve(guard.get("lock_dir") or "/tmp"),
    }
    cfg["path"] = os.path.abspath(path)
    return cfg


def secrets_from_env(cfg, environ=None):
    environ = os.environ if environ is None else environ
    out = []
    for name in cfg.get("redact_env") or []:
        value = (environ.get(name) or "").strip()
        if len(value) >= 8:
            out.append(value)
    return out


def jsonl_logger(path):
    """One JSON object per line. No message text, no token: ids, kinds and errors."""
    if not path:
        return None
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)

    def log(event, fields):
        import time as _time
        row = {"at": round(_time.time(), 3), "event": event}
        for key, value in (fields or {}).items():
            row[key] = value
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")
    return log
