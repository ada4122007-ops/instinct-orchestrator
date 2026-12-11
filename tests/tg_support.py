"""Test doubles for the Telegram front: a bot that never leaves the process, a queue
that never leaves the process, and a clock a test can move."""
import itertools
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from orchestrator.telegram.queue import QueueError  # noqa: E402

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TEAM = os.path.join(REPO, "agents", "team.json")


class Clock(object):
    def __init__(self, start=1000.0):
        self.now = float(start)
        self.slept = []

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.now += float(seconds)

    def advance(self, seconds):
        self.now += float(seconds)


class FakeTelegram(object):
    """The four calls the front makes, in memory."""

    def __init__(self, bot_id=424242, username="InstinctagentBot"):
        self.bot_id = bot_id
        self.username = username
        self.updates = []
        self.sent = []
        self.typing = []
        self.fail_sends = 0
        self._ids = itertools.count(1000)

    # -- Bot API ---------------------------------------------------------
    def get_me(self):
        return {"id": self.bot_id, "username": self.username, "is_bot": True,
                "can_read_all_group_messages": True}

    def get_updates(self, offset=None, timeout=25, limit=50, allowed_updates=None):
        out = [u for u in self.updates
               if offset is None or u["update_id"] >= offset]
        return out[:limit]

    def send_message(self, chat_id, text, reply_to_message_id=None,
                     disable_preview=True, retries=2, thread_id=None):
        if self.fail_sends:
            self.fail_sends -= 1
            raise RuntimeError("send failed on purpose")
        message_id = next(self._ids)
        self.sent.append({"chat_id": chat_id, "text": text,
                          "reply_to": reply_to_message_id, "message_id": message_id,
                          "thread_id": thread_id})
        return [{"message_id": message_id}]

    def send_typing(self, chat_id):
        self.typing.append(chat_id)
        return True

    def delete_webhook(self):
        return True

    # -- helpers ---------------------------------------------------------
    def push(self, text, *, chat_id=-1005706228906, user_id=555, username="abdallah",
             message_id=None, update_id=None, from_bot=False, reply_to_bot=False,
             chat_type="supergroup", thread_id=None):
        update_id = update_id if update_id is not None else next(self._ids)
        message_id = message_id if message_id is not None else next(self._ids)
        msg = {"message_id": message_id, "date": 1765000000,
               "chat": {"id": chat_id, "type": chat_type},
               "from": {"id": user_id, "username": username, "is_bot": from_bot},
               "text": text}
        if thread_id is not None:
            msg["message_thread_id"] = int(thread_id)
            msg["is_topic_message"] = True
        if reply_to_bot:
            msg["reply_to_message"] = {"message_id": message_id - 1,
                                       "from": {"id": self.bot_id,
                                                "username": self.username, "is_bot": True}}
        update = {"update_id": update_id, "message": msg}
        self.updates.append(update)
        return update

    def texts(self):
        return [s["text"] for s in self.sent]

    def last(self):
        return self.sent[-1] if self.sent else None


class FakeQueue(object):
    """The queue interface, with results a test sets by hand."""

    def __init__(self):
        self.tasks = {}
        self.canceled = []
        self.fail_next = None

    def describe(self):
        return {"kind": "fake"}

    def submit(self, task_id, prompt, requires=("llm",), effect=None, max_attempts=None):
        if self.fail_next:
            err, self.fail_next = self.fail_next, None
            raise err
        if task_id in self.tasks:
            raise QueueError("task %r already exists in the inbox" % task_id, kind="duplicate")
        self.tasks[task_id] = {"prompt": prompt, "requires": list(requires),
                               "effect": effect, "state": "accepted", "doc": None,
                               "reason": None, "max_attempts": max_attempts}
        return task_id

    def status(self, task_id):
        task = self.tasks.get(task_id)
        if task is None:
            return {"state": "unknown", "terminal": False}
        if task["reason"]:
            return {"state": "rejected", "terminal": True, "reason": task["reason"]}
        if task["doc"] is not None:
            return {"state": task["doc"].get("status", "completed"), "terminal": True,
                    "result": task["doc"]}
        return {"state": task["state"], "terminal": False}

    def result(self, task_id):
        task = self.tasks.get(task_id) or {}
        return task.get("doc")

    def cancel(self, task_id):
        if task_id in self.tasks:
            self.canceled.append(task_id)
            return True
        return False

    def can_cancel(self):
        return False

    # -- helpers ---------------------------------------------------------
    def complete(self, task_id, answer, verifier="schema"):
        self.tasks[task_id]["doc"] = {
            "id": task_id, "status": "completed", "attempts": 1,
            "output": {"answer": answer, "model": "fake"},
            "verification": {"verifier": verifier, "passed": True}}
        return self.tasks[task_id]["doc"]

    def fail(self, task_id, kind="permanent", error="the worker gave up"):
        self.tasks[task_id]["doc"] = {"id": task_id, "status": "failed", "attempts": 2,
                                      "failure_kind": kind, "error": error}
        return self.tasks[task_id]["doc"]

    def reject(self, task_id, reason="effect not authorized: email on someone"):
        self.tasks[task_id]["reason"] = reason
        return reason

    def last_task(self):
        if not self.tasks:
            return None, None
        key = list(self.tasks)[-1]
        return key, self.tasks[key]


def bridge_fixture(tmpdir, *, generate=None, allowed_users=(555,), addressed_only=True,
                   default_agent="gemini", api=None, queue=None, clock=None,
                   roster_path=TEAM, state_name="state.json", rooms=None,
                   context_messages=15):
    """A bridge wired to in-process doubles, with the real roster and real souls."""
    from orchestrator.telegram import roster as roster_mod
    from orchestrator.telegram.bridge import Bridge, State
    from orchestrator.telegram.leader import Leader

    api = api or FakeTelegram()
    queue = queue or FakeQueue()
    clock = clock or Clock()
    team = roster_mod.load(roster_path)
    leader = Leader(team, generate=generate, default_agent=default_agent)
    state = State(os.path.join(tmpdir, state_name))
    bridge = Bridge(api, queue, team, leader, state,
                    allowed_chats=[-1005706228906], allowed_users=allowed_users,
                    rooms=rooms, context_messages=context_messages,
                    bot_username=api.username, bot_id=api.bot_id,
                    addressed_only=addressed_only, poll_timeout=1, max_pending=5,
                    task_timeout=600, stall_notice=60, send_interval=0.0,
                    base_dir=tmpdir, clock=clock, sleeper=clock.sleep)
    return bridge, api, queue, clock


def read_json(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)
