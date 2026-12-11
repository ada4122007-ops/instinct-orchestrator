"""The front's config refuses a setup that would answer strangers or lose state."""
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


class ConfigTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def write(self, **over):
        doc = {"base_dir": "data", "token_file": "bot.token",
               "allowed_chats": [-1005706228906], "allowed_users": [555],
               "roster": os.path.join(tg_support.REPO, "agents", "team.json")}
        doc.update(over)
        for key, value in list(doc.items()):
            if value is None:
                doc.pop(key)
        path = os.path.join(self.dir, "telegram.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(doc, f)
        return path

    def test_a_minimal_config_loads_and_paths_are_made_absolute(self):
        cfg = config_mod.load(self.write())
        self.assertTrue(os.path.isabs(cfg["base_dir"]))
        self.assertTrue(os.path.isabs(cfg["token_file"]))
        self.assertEqual(cfg["queue"], "inbox")
        self.assertEqual(cfg["state_file"], os.path.join(cfg["base_dir"], "telegram-state.json"))

    def test_an_unknown_key_is_refused(self):
        with self.assertRaises(config_mod.ConfigError):
            config_mod.load(self.write(surprise=True))

    def test_rooms_are_parsed_into_chat_topic_agent(self):
        cfg = config_mod.load(self.write(rooms=[
            {"chat_id": -1005706228906, "thread_id": 11, "agent": "@Gemini"},
            {"chat_id": -1005706228906, "agent": "perplexity", "allowed_users": [5]},
        ]))
        self.assertEqual(cfg["rooms"][0], {"chat_id": -1005706228906, "thread_id": 11,
                                           "mode": "solo", "leader": False,
                                           "agent": "gemini", "allowed_users": []})
        self.assertEqual(cfg["rooms"][1]["thread_id"], None)
        self.assertEqual(cfg["rooms"][1]["allowed_users"], [5])

    def test_a_room_with_an_unknown_key_is_refused(self):
        with self.assertRaises(config_mod.ConfigError):
            config_mod.load(self.write(rooms=[{"chat_id": -1005706228906,
                                               "agent": "gemini", "colour": "red"}]))

    def test_no_rooms_means_the_team_room_only(self):
        cfg = config_mod.load(self.write())
        self.assertEqual(cfg["rooms"], [])

    def test_a_config_that_would_answer_any_room_is_refused(self):
        with self.assertRaises(config_mod.ConfigError):
            config_mod.load(self.write(allowed_chats=[]))

    def test_a_config_without_a_token_is_refused(self):
        doc = {"base_dir": "data", "allowed_chats": [-1005706228906],
               "token_file": None, "token_env": None,
               "roster": os.path.join(tg_support.REPO, "agents", "team.json")}
        path = os.path.join(self.dir, "telegram.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(doc, f)
        with self.assertRaises(config_mod.ConfigError):
            config_mod.load(path)

    def test_an_explicit_null_token_env_turns_off_the_environment_fallback(self):
        doc = {"base_dir": "data", "allowed_chats": [-1005706228906],
               "token_file": "bot.token", "token_env": None,
               "roster": os.path.join(tg_support.REPO, "agents", "team.json")}
        path = os.path.join(self.dir, "telegram.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(doc, f)
        cfg = config_mod.load(path)
        self.assertIsNone(cfg["token_env"])

    def test_inbox_needs_a_base_dir(self):
        with self.assertRaises(config_mod.ConfigError):
            config_mod.load(self.write(base_dir=None, state_file="state.json"))

    def test_http_needs_a_url_and_a_token(self):
        with self.assertRaises(config_mod.ConfigError):
            config_mod.load(self.write(base_dir=None, queue="http", http={"token_env": "X"}))
        with self.assertRaises(config_mod.ConfigError):
            config_mod.load(self.write(base_dir=None, queue="http",
                                       http={"base_url": "http://127.0.0.1:8765"}))

    def test_a_poll_timeout_telegram_would_reject_is_refused(self):
        with self.assertRaises(config_mod.ConfigError):
            config_mod.load(self.write(poll_timeout=500))

    def test_a_missing_roster_is_refused(self):
        with self.assertRaises(config_mod.ConfigError):
            config_mod.load(self.write(roster=None))

    def test_secrets_are_taken_from_the_named_variables(self):
        cfg = config_mod.load(self.write(redact_env=["TG", "SHORT"]))
        secrets = config_mod.secrets_from_env(cfg, {"TG": "longenoughvalue", "SHORT": "abc"})
        self.assertEqual(secrets, ["longenoughvalue"])


class BuildTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def cfg(self, **over):
        doc = {"base_dir": os.path.join(self.dir, "data"),
               "token_file": "bot.token",
               "allowed_chats": [-1005706228906], "allowed_users": [555],
               "roster": os.path.join(tg_support.REPO, "agents", "team.json")}
        doc.update(over)
        path = os.path.join(self.dir, "telegram.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(doc, f)
        with open(os.path.join(self.dir, "bot.token"), "w") as f:
            f.write("123456:AAHfake-token-for-tests\n")
        return config_mod.load(path)

    def test_a_bridge_is_built_from_the_config_without_touching_the_network(self):
        bridge = app_mod.build(self.cfg(), environ={}, api=tg_support.FakeTelegram(),
                               queue=tg_support.FakeQueue())
        self.assertEqual(bridge.roster.leader_handle, "leader")
        self.assertEqual(bridge.allowed_chats, {-1005706228906})
        self.assertEqual(bridge.allowed_users, {555})

    def test_without_a_provider_key_the_leader_has_no_model_and_says_so(self):
        bridge = app_mod.build(self.cfg(), environ={}, api=tg_support.FakeTelegram(),
                               queue=tg_support.FakeQueue())
        self.assertFalse(bridge.leader.has_model)
        self.assertTrue(any("provider key" in n for n in bridge.notes))

    def test_a_disabled_leader_model_is_reported(self):
        bridge = app_mod.build(self.cfg(leader={"enabled": False}),
                               environ={"GEMINI_API_KEY": "x"},
                               api=tg_support.FakeTelegram(), queue=tg_support.FakeQueue())
        self.assertFalse(bridge.leader.has_model)
        self.assertTrue(any("disabled" in n for n in bridge.notes))

    def test_a_default_agent_that_is_not_in_the_roster_is_refused(self):
        with self.assertRaises(config_mod.ConfigError):
            app_mod.build(self.cfg(default_agent="claude"), environ={},
                          api=tg_support.FakeTelegram(), queue=tg_support.FakeQueue())

    def test_the_bot_identity_is_learned_from_get_me(self):
        # The same build must work for whatever bot the owner points it at, whatever he
        # named it in @BotFather: the name comes from the token, never from the config.
        api = tg_support.FakeTelegram(username="AIAgentsBot")
        bridge = app_mod.build(self.cfg(), environ={}, api=api,
                               queue=tg_support.FakeQueue())
        self.assertEqual(bridge.bot_username, "AIAgentsBot")

    def test_an_unreadable_identity_is_reported_not_fatal(self):
        api = tg_support.FakeTelegram()
        api.get_me = lambda: (_ for _ in ()).throw(RuntimeError("401 Unauthorized"))
        bridge = app_mod.build(self.cfg(), environ={}, api=api,
                               queue=tg_support.FakeQueue())
        self.assertIsNone(bridge.bot_username)
        self.assertTrue(any("getMe" in n for n in bridge.notes))

    def test_a_reserved_name_that_is_the_rooms_own_source_is_not_a_conflict(self):
        # The sample config reserves TELEGRAM_BOT_TOKEN while reading its own token from
        # it; that is the same token, not a second poller, so it must not stop the room.
        cfg = self.cfg(token_file=None, token_env="TELEGRAM_BOT_TOKEN",
                       token_guard={"reserved_env": ["TELEGRAM_BOT_TOKEN",
                                                     "TELEGRAM_BRIDGE_TOKEN"],
                                    "reserved_files": []})
        self.assertEqual(cfg["token_guard"]["reserved_env"], ["TELEGRAM_BRIDGE_TOKEN"])

    def test_a_different_reserved_token_still_refuses(self):
        # The one-poller rule still holds for another process's token: only the room's
        # own source is exempt.
        other = os.path.join(self.dir, "bridge.token")
        with open(other, "w") as f:
            f.write("123456:AAHfake-token-for-tests\n")     # the same value as bot.token
        cfg = self.cfg(token_guard={"reserved_env": [], "reserved_files": [other]})
        with self.assertRaises(Exception) as caught:
            app_mod.build(cfg, environ={}, api=None, queue=tg_support.FakeQueue())
        self.assertIn("bridge.token", str(caught.exception))

    def test_the_rooms_own_token_file_is_not_a_reserved_file(self):
        cfg = self.cfg(token_guard={"reserved_env": [], "reserved_files": ["bot.token"]})
        self.assertEqual(cfg["token_guard"]["reserved_files"], [])

    def test_the_shipped_sample_config_loads(self):
        sample = os.path.join(tg_support.REPO, "deploy", "telegram.config.sample.json")
        with open(sample, encoding="utf-8") as f:
            doc = json.load(f)
        doc["token_file"] = os.path.join(self.dir, "bot.token")
        doc["roster"] = os.path.join(tg_support.REPO, "agents", "team.json")
        doc["base_dir"] = os.path.join(self.dir, "data")
        path = os.path.join(self.dir, "sample.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(doc, f)
        cfg = config_mod.load(path)
        self.assertEqual(cfg["allowed_chats"], [-1005706228906])

    def test_the_logger_writes_one_json_object_per_line(self):
        log = config_mod.jsonl_logger(os.path.join(self.dir, "front.log"))
        log("routed", {"kind": "agent", "agents": ["gemini"]})
        log("answered", {"task_id": "t1"})
        with open(os.path.join(self.dir, "front.log"), encoding="utf-8") as f:
            rows = [json.loads(line) for line in f]
        self.assertEqual([r["event"] for r in rows], ["routed", "answered"])
        self.assertEqual(rows[0]["kind"], "agent")


if __name__ == "__main__":
    unittest.main()


class AgentBotsTests(unittest.TestCase):
    """A leader hands work over by mentioning a teammate's own bot, so the config
    carries handle -> bot username, checked like every other key."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def tearDown(self):
        import shutil
        shutil.rmtree(self.dir, ignore_errors=True)

    def load(self, **extra):
        import json, os
        from orchestrator.telegram import config as config_mod
        doc = {"base_dir": self.dir, "roster": tg_support.TEAM, "allowed_chats": [5],
               "token_env": "TELEGRAM_ROOM_BOT_TOKEN",
               "state_file": os.path.join(self.dir, "state.json")}
        doc.update(extra)
        path = os.path.join(self.dir, "telegram.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(doc, f)
        return config_mod.load(path)

    def test_bot_usernames_are_read_without_the_at(self):
        cfg = self.load(agent_bots={"Gemini": "@Geminiagent001_bot"})
        self.assertEqual(cfg["agent_bots"], {"gemini": "Geminiagent001_bot"})

    def test_a_bot_name_that_is_not_a_string_is_refused(self):
        from orchestrator.telegram import config as config_mod
        with self.assertRaises(config_mod.ConfigError):
            self.load(agent_bots={"gemini": 5})

    def test_no_agent_bots_is_fine(self):
        self.assertEqual(self.load()["agent_bots"], {})
