"""Wire the pieces from one config, so the CLI and the tests build the same object.

The only decisions made here are about what is *available*, and each one is
reported rather than assumed:

* no real provider key -> the leader runs without a model and routes to the
  default agent; it says so instead of pretending to think;
* queue 'http' -> the API client, which is also the only one that can cancel;
* queue 'inbox' -> the directory client, and a status view read from the
  service's own heartbeat.
"""
import os

from . import config as config_mod
from . import roster as roster_mod
from .api import TelegramAPI, read_token
from .guard import TokenConflict, TokenGuard
from .bridge import Bridge, State
from .leader import Leader
from . import skills as skills_mod
from .queue import HttpQueue, InboxQueue


def build_queue(cfg, environ=None):
    environ = os.environ if environ is None else environ
    if cfg["queue"] == "http":
        http = cfg["http"]
        token = read_token(http.get("token_file"), http.get("token_env") or "ORCH_API_TOKEN")
        return HttpQueue(http["base_url"], token=token, timeout=http.get("timeout") or 10.0)
    return InboxQueue(cfg["base_dir"])


def build_generate(cfg, environ=None):
    """The leader's model, or None. A mock client is never used for routing: echoing
    the prompt back is not a decision."""
    environ = os.environ if environ is None else environ
    if not cfg["leader"]["enabled"]:
        return None, "leader model disabled in the config"
    from ..service import build_client, real_provider_available
    if not real_provider_available(environ):
        return None, "no provider key in the environment (GEMINI_API_KEY or EXTRA_PROVIDERS)"
    client = build_client({"model": "auto", "gemini_model": cfg["leader"]["model"],
                           "mock_reply": None, "mock_delay": 0.0}, environ)
    timeout = cfg["leader"]["timeout"]

    def generate(prompt):
        return client.generate(prompt, timeout=timeout)
    generate.client = client
    return generate, None


def build(cfg, *, environ=None, api=None, queue=None, generate=None,
          clock=None, sleeper=None, logger=None, enforce_guard=True):
    environ = os.environ if environ is None else environ
    token = None
    if api is None:
        token = read_token(cfg.get("token_file"), cfg.get("token_env") or "TELEGRAM_BOT_TOKEN")
        api = TelegramAPI(token)
    if queue is None:
        queue = build_queue(cfg, environ)
    team = roster_mod.load(cfg["roster"])
    notes = []
    # Who the bot is comes from Telegram, not from the config or the code: the same
    # build has to work for whatever bot the owner points it at, under whatever name
    # he gave it in @BotFather. getMe is read-only and is the one call that answers it.
    bot_username = cfg.get("bot_username")
    if not bot_username:
        getme = getattr(api, "get_me", None)
        if callable(getme):
            try:
                me = getme() or {}
                bot_username = str(me.get("username") or "").lstrip("@") or None
            except Exception as e:  # noqa: BLE001 - a token that cannot identify itself is reported
                notes.append("could not read the bot identity (getMe): %s" % type(e).__name__)
    if generate is None:
        generate, why = build_generate(cfg, environ)
        if why:
            notes.append(why)
    skills_dir = cfg.get("skills_dir") or os.path.join(
        os.path.dirname(os.path.abspath(cfg["roster"])), "skills")
    tool_skills = skills_mod.load(skills_dir)
    if len(tool_skills):
        notes.append("%d tool skill(s) loaded from %s" % (len(tool_skills), skills_dir))
    leader = Leader(team, generate=generate, default_agent=cfg.get("default_agent"),
                    room_note=cfg.get("room_note") or "", skills=tool_skills)
    if leader.default_agent is None:
        raise config_mod.ConfigError("no enabled agent to dispatch to")
    if team.get(leader.default_agent) is None:
        raise config_mod.ConfigError("default_agent %r is not in the roster"
                                     % leader.default_agent)
    status_fn = None
    if cfg.get("base_dir"):
        from ..status import collect as _collect

        def status_fn():
            return _collect(cfg["base_dir"])
    kwargs = {"allowed_chats": cfg["allowed_chats"],
              "allowed_users": cfg["allowed_users"],
              "rooms": cfg.get("rooms") or [],
              "context_messages": cfg.get("context_messages", 15),
              "agent_bots": cfg.get("agent_bots") or {},
              "bot_username": bot_username,
              "bot_id": getattr(api, "bot_id", None),
              "addressed_only": cfg["addressed_only"],
              "poll_timeout": cfg["poll_timeout"],
              "max_pending": cfg["max_pending"],
              "task_timeout": cfg["task_timeout"],
              "stall_notice": cfg["stall_notice"],
              "send_interval": cfg["send_interval"],
              "base_dir": cfg.get("base_dir"),
              "secrets": config_mod.secrets_from_env(cfg, environ),
              "logger": logger or config_mod.jsonl_logger(cfg.get("log_file")),
              "status_fn": status_fn,
              "skills": tool_skills}
    if clock is not None:
        kwargs["clock"] = clock
    if sleeper is not None:
        kwargs["sleeper"] = sleeper
    state = State(cfg["state_file"])
    guard = None
    if token is not None and cfg["token_guard"]["enabled"] and enforce_guard:
        guard = TokenGuard(token,
                           reserved_env=cfg["token_guard"]["reserved_env"],
                           reserved_files=cfg["token_guard"]["reserved_files"],
                           lock_dir=cfg["token_guard"]["lock_dir"],
                           environ=environ)
        # Refuse before anything is polled: a second poller on one bot loses messages
        # silently, and a state file from another bot would inherit its offset.
        guard.check()
        guard.check_state(state.token_fingerprint)
        guard.acquire()
        state.token_fingerprint = guard.fingerprint
    bridge = Bridge(api, queue, team, leader, state, **kwargs)
    bridge.guard = guard
    bridge.notes = notes
    return bridge


def identify(api):
    """Who the token belongs to, without printing the token."""
    me = api.get_me()
    return {"id": me.get("id"), "username": me.get("username"),
            "first_name": me.get("first_name"), "is_bot": me.get("is_bot"),
            "can_read_all_group_messages": me.get("can_read_all_group_messages")}
