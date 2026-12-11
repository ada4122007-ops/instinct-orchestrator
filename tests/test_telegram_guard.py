"""One bot token, one poller: the front refuses to steal another process's updates."""
import json
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import tg_support  # noqa: E402

from orchestrator.telegram import app as app_mod  # noqa: E402
from orchestrator.telegram import config as config_mod  # noqa: E402
from orchestrator.telegram.guard import (TokenConflict, TokenGuard,  # noqa: E402
                                         fingerprint)

ROOM_TOKEN = "777001:AAHroom-only-token-value"
BRIDGE_TOKEN = "555002:AAHthe-group-bridge-token"


class FingerprintTests(unittest.TestCase):
    def test_it_is_stable_and_not_the_token(self):
        fp = fingerprint(ROOM_TOKEN)
        self.assertEqual(fp, fingerprint(ROOM_TOKEN))
        self.assertEqual(len(fp), 16)
        self.assertNotIn("AAH", fp)
        self.assertNotEqual(fp, fingerprint(BRIDGE_TOKEN))


class SourceTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_a_token_equal_to_a_reserved_variable_is_refused(self):
        guard = TokenGuard(ROOM_TOKEN, reserved_env=["TELEGRAM_BRIDGE_TOKEN"],
                           environ={"TELEGRAM_BRIDGE_TOKEN": ROOM_TOKEN}, lock_dir=None)
        with self.assertRaises(TokenConflict) as ctx:
            guard.check()
        self.assertIn("TELEGRAM_BRIDGE_TOKEN", str(ctx.exception))
        self.assertNotIn(ROOM_TOKEN, str(ctx.exception))

    def test_a_different_reserved_variable_is_not_a_conflict(self):
        guard = TokenGuard(ROOM_TOKEN, reserved_env=["TELEGRAM_BRIDGE_TOKEN"],
                           environ={"TELEGRAM_BRIDGE_TOKEN": BRIDGE_TOKEN}, lock_dir=None)
        self.assertIsNone(guard.check())

    def test_a_token_equal_to_a_reserved_file_is_refused(self):
        path = os.path.join(self.dir, "bridge.token")
        with open(path, "w") as f:
            f.write(BRIDGE_TOKEN + "\n")
        guard = TokenGuard(BRIDGE_TOKEN, reserved_files=[path], lock_dir=None)
        with self.assertRaises(TokenConflict) as ctx:
            guard.check()
        self.assertIn("bridge.token", str(ctx.exception))
        self.assertNotIn("AAH", str(ctx.exception))

    def test_every_reason_is_reported_at_once(self):
        path = os.path.join(self.dir, "bridge.token")
        with open(path, "w") as f:
            f.write(ROOM_TOKEN)
        guard = TokenGuard(ROOM_TOKEN, reserved_env=["BRIDGE"],
                           reserved_files=[path], environ={"BRIDGE": ROOM_TOKEN},
                           lock_dir=None)
        reasons = guard.conflicts()
        self.assertEqual(len(reasons), 2)


class LockTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_a_second_poller_on_the_same_host_is_refused(self):
        first = TokenGuard(ROOM_TOKEN, lock_dir=self.dir, pid=4242,
                           alive=lambda p: p == 4242)
        first.acquire()
        second = TokenGuard(ROOM_TOKEN, lock_dir=self.dir, pid=4243,
                            alive=lambda p: p == 4242)
        with self.assertRaises(TokenConflict) as ctx:
            second.acquire()
        self.assertIn("4242", str(ctx.exception))
        first.release()

    def test_the_lock_is_released_and_the_token_can_be_taken_again(self):
        first = TokenGuard(ROOM_TOKEN, lock_dir=self.dir, pid=4242)
        first.acquire()
        first.release()
        second = TokenGuard(ROOM_TOKEN, lock_dir=self.dir, pid=4243)
        second.acquire()
        second.release()

    def test_a_lock_left_by_a_dead_process_is_taken_over(self):
        path = os.path.join(self.dir, "orchestrator-telegram-%s.lock"
                            % fingerprint(ROOM_TOKEN))
        with open(path, "w") as f:
            f.write("999999 %s\n" % fingerprint(ROOM_TOKEN))
        guard = TokenGuard(ROOM_TOKEN, lock_dir=self.dir, pid=4242,
                           alive=lambda p: False)
        self.assertIsNone(guard.check())
        guard.acquire()
        guard.release()

    def test_a_different_token_is_a_different_lock(self):
        first = TokenGuard(ROOM_TOKEN, lock_dir=self.dir, pid=4242)
        first.acquire()
        other = TokenGuard(BRIDGE_TOKEN, lock_dir=self.dir, pid=4243)
        other.acquire()
        first.release()
        other.release()

    def test_the_state_of_another_token_is_refused(self):
        guard = TokenGuard(ROOM_TOKEN, lock_dir=None)
        with self.assertRaises(TokenConflict):
            guard.check_state(fingerprint(BRIDGE_TOKEN))
        self.assertIsNone(guard.check_state(fingerprint(ROOM_TOKEN)))
        self.assertIsNone(guard.check_state(None))


class BuildGuardTests(unittest.TestCase):
    """The requirement itself: the room must not run on the bridge's token."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.lock_dir = os.path.join(self.dir, "locks")
        self.room_token = os.path.join(self.dir, "room.token")
        with open(self.room_token, "w") as f:
            f.write(ROOM_TOKEN + "\n")

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def cfg(self, **over):
        doc = {"base_dir": os.path.join(self.dir, "data"),
               "token_file": self.room_token,
               "token_env": None,
               "allowed_chats": [-1005706228906], "allowed_users": [555],
               "roster": os.path.join(tg_support.REPO, "agents", "team.json"),
               "token_guard": {"lock_dir": self.lock_dir},
               "queue": "inbox"}
        doc.update(over)
        path = os.path.join(self.dir, "telegram.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(doc, f)
        return config_mod.load(path)

    def test_the_room_token_is_locked_and_recorded(self):
        bridge = app_mod.build(self.cfg(), environ={})
        self.assertIsNotNone(bridge.guard)
        self.assertEqual(bridge.state.token_fingerprint, fingerprint(ROOM_TOKEN))
        bridge.stop()

    def test_a_second_start_on_the_same_token_is_refused(self):
        first = app_mod.build(self.cfg(), environ={})
        with self.assertRaises(TokenConflict):
            app_mod.build(self.cfg(), environ={})
        first.stop()
        second = app_mod.build(self.cfg(), environ={})   # released, so this is fine
        second.stop()

    def test_the_bridge_token_named_in_the_config_is_refused(self):
        bridge_token_file = os.path.join(self.dir, "bridge.token")
        with open(bridge_token_file, "w") as f:
            f.write(ROOM_TOKEN)
        with open(self.room_token, "w") as f:
            f.write(ROOM_TOKEN)
        cfg = self.cfg(token_guard={"lock_dir": self.lock_dir,
                                    "reserved_files": [bridge_token_file]})
        with self.assertRaises(TokenConflict) as ctx:
            app_mod.build(cfg, environ={})
        self.assertIn("bridge.token", str(ctx.exception))

    def test_a_bridge_token_in_the_environment_is_refused(self):
        cfg = self.cfg(token_guard={"lock_dir": self.lock_dir,
                                    "reserved_env": ["TELEGRAM_BRIDGE_TOKEN"]})
        with self.assertRaises(TokenConflict):
            app_mod.build(cfg, environ={"TELEGRAM_BRIDGE_TOKEN": ROOM_TOKEN})

    def test_the_guard_can_be_turned_off_explicitly(self):
        cfg = self.cfg(token_guard={"lock_dir": self.lock_dir, "enabled": False})
        bridge = app_mod.build(cfg, environ={})
        self.assertIsNone(bridge.guard)
        bridge.stop()

    def test_a_state_file_from_another_token_is_refused(self):
        bridge = app_mod.build(self.cfg(), environ={})
        path = bridge.state.path
        bridge.state.save()          # what the first poll would have written
        bridge.stop()
        doc = tg_support.read_json(path)
        doc["token"] = fingerprint(BRIDGE_TOKEN)
        with open(path, "w") as f:
            json.dump(doc, f)
        with self.assertRaises(TokenConflict):
            app_mod.build(self.cfg(), environ={})

    def test_the_cli_exits_three_when_the_token_is_taken(self):
        from orchestrator.telegram import __main__ as cli
        first = app_mod.build(self.cfg(), environ={})
        try:
            rc = cli.main(["--config", os.path.join(self.dir, "telegram.json"), "--once"])
            self.assertEqual(rc, 3)
        finally:
            first.stop()


if __name__ == "__main__":
    unittest.main()
