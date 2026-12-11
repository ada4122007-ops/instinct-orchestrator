"""A whole round trip with the network off and nothing mocked except the bot.

    python3 examples/telegram_offline_demo.py

What actually runs: the real ``Service`` (mock model, the same code path a live task
takes), the real ``InboxQueue`` writing the documented inbox file, the real roster and
soul files, and the real bridge loop. The only stand-in is Telegram itself, which is
replaced by an in-process object with the same four calls, because this demo must not
touch the owner's account.

The point is to show the four things a person would notice: the room answers, the work
is queued once, the verdict comes back with the answer, and an unaddressed message in a
group is left alone.
"""
import json
import os
import shutil
import sys
import tempfile
import threading
import time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

from orchestrator.service import Service  # noqa: E402
from orchestrator.telegram import roster as roster_mod  # noqa: E402
from orchestrator.telegram.bridge import Bridge, State  # noqa: E402
from orchestrator.telegram.leader import Leader  # noqa: E402
from orchestrator.telegram.queue import InboxQueue  # noqa: E402
from tests.tg_support import Clock, FakeTelegram  # noqa: E402

CHAT = -1005706228906


def banner(title):
    print("\n== %s ==" % title)


def main():
    base = tempfile.mkdtemp(prefix="tg-demo-")
    api = FakeTelegram()
    clock = Clock()
    try:
        config_path = os.path.join(base, "service.json")
        with open(config_path, "w") as f:
            json.dump({"base_dir": base, "model": "mock", "workers": 1,
                       "poll_interval": 0.02, "exit_when_idle": True,
                       "mock_reply": json.dumps({"answer": "٥٦ - ٧×٨ = ٥٦"})}, f)
        service = Service(config_path)
        thread = threading.Thread(target=service.run, name="service", daemon=True)
        thread.start()

        team = roster_mod.load(os.path.join(REPO, "agents", "team.json"))
        bridge = Bridge(api, InboxQueue(base), team, Leader(team, default_agent="gemini"),
                        State(os.path.join(base, "telegram-state.json")),
                        allowed_chats=[CHAT], allowed_users=[555],
                        bot_username=api.username, bot_id=api.bot_id,
                        addressed_only=True, poll_timeout=1, send_interval=0.0,
                        base_dir=base, clock=clock, sleeper=clock.sleep)

        banner("1. a message in the group, addressed to @gemini")
        api.push("@gemini ٧ × ٨ كام؟")
        bridge.poll_once()
        print("room: %s" % api.last()["text"].replace("\n", " | "))
        task_id = list(bridge.state.pending)[0]
        inbox_file = os.path.join(base, "inbox", task_id + ".json")
        print("inbox file written: %s" % os.path.basename(inbox_file))
        print("prompt starts: %r" % json.load(open(inbox_file))["prompt"][:60])

        banner("2. the real service runs it and writes a verdict")
        deadline = time.time() + 30
        result_path = os.path.join(base, "results", task_id + ".json")
        while time.time() < deadline and not os.path.exists(result_path):
            time.sleep(0.05)
        if not os.path.exists(result_path):
            print("FAILED: no result file appeared")
            return 1
        result = json.load(open(result_path))
        print("result: status=%s attempts=%s verification=%s"
              % (result["status"], result.get("attempts"), result.get("verification")))

        banner("3. the answer comes back to the message that asked")
        bridge.poll_once()
        print("room: %s" % api.last()["text"].replace("\n", " | "))
        print("pending now: %s" % (bridge.state.pending or "empty"))

        banner("4. an unaddressed message in the group is not work")
        before = len(api.sent)
        api.push("المحاضرة الجديدة صعبة")
        bridge.poll_once()
        print("messages sent for it: %d (expected 0)" % (len(api.sent) - before))

        banner("5. the room knows its team")
        api.push("/agents")
        bridge.poll_once()
        print(api.last()["text"])

        banner("6. a second delivery of the same update is not a second task")
        update = api.updates[0]
        api.updates.append(dict(update))
        bridge.poll_once()
        waiting = [n for n in os.listdir(os.path.join(base, "inbox")) if n.endswith(".json")]
        accepted_dir = os.path.join(base, "inbox", "accepted")
        accepted = [n for n in os.listdir(accepted_dir) if n.endswith(".json")] \
            if os.path.isdir(accepted_dir) else []
        print("tasks on disk: %d waiting + %d accepted (expected 0 + 1)"
              % (len(waiting), len(accepted)))

        service.request_stop()
        thread.join(timeout=10)
        print("\nservice stopped: %s" % (not thread.is_alive()))
        return 0
    finally:
        shutil.rmtree(base, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
