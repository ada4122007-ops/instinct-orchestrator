"""    python -m orchestrator.telegram --config telegram.json            # run the room
    python -m orchestrator.telegram --config telegram.json --once     # one pass, for tests
    python -m orchestrator.telegram --config telegram.json --check    # who is the token
    python -m orchestrator.telegram --config telegram.json --agents   # the team, as the room sees it
    python -m orchestrator.telegram --config telegram.json --route "..."  # how one message routes

``--check`` makes one read-only call (``getMe``) and prints the bot's username and id:
it proves the token works without sending anything to anybody. ``--route`` runs the
real parser and the real leader decision on a piece of text and prints the outcome
without touching the queue, which is how a routing change is reviewed before it can
move a single task.
"""
import argparse
import json
import os
import signal
import sys
import time

from . import app as app_mod
from . import config as config_mod
from . import protocol


def _parser():
    ap = argparse.ArgumentParser(prog="python -m orchestrator.telegram",
                                 description="A Telegram room that hands work to the orchestrator.")
    ap.add_argument("--config", required=True)
    ap.add_argument("--once", action="store_true", help="one poll, then exit")
    ap.add_argument("--budget-seconds", type=int, default=0, metavar="N",
                    help="poll for N seconds, then exit (a scheduled run)")
    ap.add_argument("--check", action="store_true", help="call getMe and print the bot identity")
    ap.add_argument("--agents", action="store_true", help="print the roster")
    ap.add_argument("--route", metavar="TEXT", help="print how TEXT routes, without dispatching")
    ap.add_argument("--json", action="store_true", help="machine-readable output for --check/--route")
    return ap


def main(argv=None):
    args = _parser().parse_args(sys.argv[1:] if argv is None else argv)
    try:
        cfg = config_mod.load(args.config)
    except config_mod.ConfigError as e:
        print("error: %s" % e, file=sys.stderr)
        return 2

    if args.agents:
        from . import roster as roster_mod
        try:
            team = roster_mod.load(cfg["roster"])
        except roster_mod.RosterError as e:
            print("error: %s" % e, file=sys.stderr)
            return 2
        print(team.describe())
        return 0

    from .api import TelegramAuthError, TelegramError
    from .guard import TokenConflict
    try:
        bridge = app_mod.build(cfg)
    except TokenConflict as e:
        # Exit 3: the token is already in use. Never 2 (bad config), never 0.
        print("error: refusing to start: %s" % e, file=sys.stderr)
        return 3
    except (config_mod.ConfigError, Exception) as e:  # noqa: BLE001 - startup errors are messages
        print("error: %s: %s" % (type(e).__name__, e), file=sys.stderr)
        return 2
    for note in getattr(bridge, "notes", []):
        print("note: %s" % note, file=sys.stderr)

    if args.check:
        try:
            info = app_mod.identify(bridge.api)
        except Exception as e:  # noqa: BLE001 - a bad token is the answer here
            print("error: %s" % e, file=sys.stderr)
            return 1
        print(json.dumps(info, ensure_ascii=False) if args.json
              else "bot @%s (id %s)" % (info.get("username"), info.get("id")))
        return 0

    if args.route:
        incoming = protocol.Incoming(update_id=0, chat_id=cfg["allowed_chats"][0],
                                     chat_type="group", message_id=1, user_id=0,
                                     username="owner", text=args.route)
        route = protocol.route(incoming, bridge.roster, bridge.bot_username,
                               addressed_only=cfg["addressed_only"])
        out = {"kind": route.kind, "agents": route.agents, "text": route.text,
               "command": route.command, "reason": route.reason}
        if route.kind in (protocol.KIND_LEADER, protocol.KIND_AGENT, protocol.KIND_FANOUT) \
                and route.text:
            decision = bridge.leader.decide(route.text)
            out["decision"] = {"action": decision.action, "agent": decision.agent,
                               "prompt": decision.prompt[:400], "reply": decision.reply,
                               "effect": decision.effect, "note": decision.note}
        print(json.dumps(out, ensure_ascii=False, indent=2) if args.json
              else json.dumps(out, ensure_ascii=False))
        return 0

    def _stop(*_):
        bridge.stop()

    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            signal.signal(sig, _stop)
        except (ValueError, OSError):
            pass

    if getattr(bridge, "guard", None) is not None:
        print("token %s is locked to this process" % bridge.guard.fingerprint,
              file=sys.stderr)
    print("telegram front: %d room(s), %d agent(s), leader model %s"
          % (len(cfg["allowed_chats"]), len(bridge.roster.agents),
             "on" if bridge.leader.has_model else "off"), file=sys.stderr)
    try:
        if args.once:
            handled = bridge.poll_once()
            print("handled %d update(s), %d pending" % (handled, len(bridge.state.pending)))
            return 0
        if args.budget_seconds:
            # A scheduled run: poll for a while, then leave. The offset is saved, so
            # messages that arrive between runs are taken by the next one.
            end = time.time() + max(1, args.budget_seconds)
            handled = 0
            while not bridge.stopping and time.time() < end:
                try:
                    handled += bridge.poll_once()
                except TelegramAuthError:
                    # A wrong or revoked token is not a blip: fail the run so the
                    # scheduler reports it instead of retrying quietly for a day.
                    raise
                except TelegramError as e:
                    print("poll failed (%s): %s" % (e.kind, e), file=sys.stderr)
                    bridge._sleep(min(30.0, max(2.0, getattr(e, "retry_after", 0) or 2.0)))
            print("budget spent: handled %d update(s), %d pending"
                  % (handled, len(bridge.state.pending)))
            return 0
        try:
            bridge.api.delete_webhook()
        except Exception:  # noqa: BLE001 - long polling works either way on a fresh bot
            pass
        bridge.run()
        return 0
    except TelegramAuthError as e:
        # The token is wrong or revoked. Exit 4: a different failure from a bad config
        # (2) or a token already in use (3), so a scheduler can tell them apart.
        print("error: the bot token was rejected: %s" % e, file=sys.stderr)
        return 4
    finally:
        bridge.stop()


if __name__ == "__main__":
    raise SystemExit(main())
