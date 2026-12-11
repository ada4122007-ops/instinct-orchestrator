"""One agent's own room: a forum topic (or a whole chat) that belongs to one agent.

The owner asked to talk to each agent on its own, with one bot for the whole team.
These tests hold the routing: a message in an agent's topic is that agent's task
with no @ and no leader, the answer goes back to the same topic, two topics never
mix, and the team room keeps working exactly as it did.
"""
import json
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import tg_support  # noqa: E402

CHAT = -1005706228906
TOPIC_GEMINI = 11
TOPIC_PERPLEXITY = 22


class RoomTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def make(self, rooms):
        self.bridge, self.api, self.queue, self.clock = tg_support.bridge_fixture(
            self.dir, rooms=rooms)
        return self.bridge

    def say(self, text, thread_id=None):
        update = self.api.push(text, thread_id=thread_id)
        self.bridge.poll_once()
        return update

    def test_a_message_in_a_topic_goes_to_that_agent_without_a_mention(self):
        self.make([{"chat_id": CHAT, "thread_id": TOPIC_GEMINI, "agent": "gemini"}])
        self.say("لخص المحاضرة", thread_id=TOPIC_GEMINI)
        self.assertEqual(len(self.queue.tasks), 1)
        _task_id, task = self.queue.last_task()
        self.assertEqual(task["requires"], ["llm"])
        self.assertIn("Gemini", self.api.last()["text"])

    def test_the_answer_goes_back_to_the_same_topic(self):
        self.make([{"chat_id": CHAT, "thread_id": TOPIC_GEMINI, "agent": "gemini"}])
        self.say("لخص المحاضرة", thread_id=TOPIC_GEMINI)
        self.assertEqual(self.api.last()["thread_id"], TOPIC_GEMINI)

    def test_two_topics_are_two_agents_and_never_mix(self):
        self.make([
            {"chat_id": CHAT, "thread_id": TOPIC_GEMINI, "agent": "gemini"},
            {"chat_id": CHAT, "thread_id": TOPIC_PERPLEXITY, "agent": "perplexity"},
        ])
        self.say("مهمة أ", thread_id=TOPIC_GEMINI)
        first = self.queue.last_task()[0]
        self.say("مهمة ب", thread_id=TOPIC_PERPLEXITY)
        second = self.queue.last_task()[0]
        self.assertNotEqual(first, second)
        self.assertIn("gemini", first)
        self.assertIn("perplexity", second)
        # the ack for the second message landed in the second topic only
        self.assertEqual(self.api.last()["thread_id"], TOPIC_PERPLEXITY)
        self.assertEqual([m["thread_id"] for m in self.api.sent],
                         [TOPIC_GEMINI, TOPIC_PERPLEXITY])

    def test_a_topic_that_belongs_to_nobody_still_needs_a_mention(self):
        self.make([{"chat_id": CHAT, "thread_id": TOPIC_GEMINI, "agent": "gemini"}])
        self.say("كلام عادي", thread_id=99)
        self.assertEqual(self.queue.tasks, {})

    def test_a_room_for_the_whole_chat_answers_any_topic_in_it(self):
        self.make([{"chat_id": CHAT, "agent": "gemini"}])
        self.say("مهمة", thread_id=TOPIC_GEMINI)
        self.assertEqual(len(self.queue.tasks), 1)

    def test_a_specific_topic_wins_over_the_whole_chat_room(self):
        self.make([
            {"chat_id": CHAT, "agent": "gemini"},
            {"chat_id": CHAT, "thread_id": TOPIC_PERPLEXITY, "agent": "perplexity"},
        ])
        self.say("مهمة", thread_id=TOPIC_PERPLEXITY)
        self.assertIn("perplexity", self.queue.last_task()[0])

    def test_commands_still_work_inside_an_agents_topic(self):
        # In an agent's own room /agents names that agent, not the team.
        self.make([{"chat_id": CHAT, "thread_id": TOPIC_GEMINI, "agent": "gemini"}])
        self.say("/agents", thread_id=TOPIC_GEMINI)
        text = self.api.last()["text"]
        self.assertIn("Gemini", text)
        self.assertNotIn("@perplexity", text)
        self.assertEqual(self.queue.tasks, {})

    def test_the_team_room_is_unchanged_when_rooms_are_configured(self):
        self.make([{"chat_id": CHAT, "thread_id": TOPIC_GEMINI, "agent": "gemini"}])
        self.say("@perplexity دوّر")
        self.assertEqual(len(self.queue.tasks), 1)
        self.assertIn("perplexity", self.queue.last_task()[0])

    def test_a_room_may_limit_who_can_talk_to_that_agent(self):
        self.make([{"chat_id": CHAT, "thread_id": TOPIC_GEMINI, "agent": "gemini",
                    "allowed_users": [999]}])
        self.say("مهمة", thread_id=TOPIC_GEMINI)
        self.assertEqual(self.queue.tasks, {})


if __name__ == "__main__":
    unittest.main()


class SharedContextTests(unittest.TestCase):
    """The owner wants one shared context: every agent sees what was asked in the
    room, whichever topic it came from. Routing decides who answers, not who sees."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def make(self, **kw):
        self.bridge, self.api, self.queue, self.clock = tg_support.bridge_fixture(
            self.dir, **kw)

    def say(self, text, thread_id=None):
        self.api.push(text, thread_id=thread_id)
        self.bridge.poll_once()

    def test_an_agent_in_one_topic_sees_a_message_from_another_topic(self):
        self.make(rooms=[{"chat_id": CHAT, "thread_id": TOPIC_GEMINI, "agent": "gemini"},
                         {"chat_id": CHAT, "thread_id": TOPIC_PERPLEXITY, "agent": "perplexity"}])
        self.say("المهمة الأولى: لخص الفصل الأول", thread_id=TOPIC_GEMINI)
        self.say("كمل من اللي قبله", thread_id=TOPIC_PERPLEXITY)
        _task_id, task = self.queue.last_task()
        self.assertIn("ROOM CONTEXT", task["prompt"])
        self.assertIn("لخص الفصل الأول", task["prompt"])

    def test_the_context_carries_the_topic_each_message_came_from(self):
        self.make(rooms=[{"chat_id": CHAT, "thread_id": TOPIC_GEMINI, "agent": "gemini"}])
        self.say("سؤال في topic gemini", thread_id=TOPIC_GEMINI)
        self.say("سؤال في topic تاني", thread_id=99)
        self.say("مهمة", thread_id=TOPIC_GEMINI)
        _task_id, task = self.queue.last_task()
        self.assertIn("topic %d" % TOPIC_GEMINI, task["prompt"])
        self.assertIn("topic 99", task["prompt"])

    def test_the_context_can_be_switched_off(self):
        self.make(context_messages=0,
                  rooms=[{"chat_id": CHAT, "thread_id": TOPIC_GEMINI, "agent": "gemini"}])
        self.say("رسالة قديمة", thread_id=TOPIC_GEMINI)
        self.say("مهمة", thread_id=TOPIC_GEMINI)
        _task_id, task = self.queue.last_task()
        self.assertNotIn("ROOM CONTEXT", task["prompt"])

    def test_the_team_room_shares_context_too(self):
        self.make()
        self.say("@gemini لخص الفصل")
        self.say("@perplexity دور على المصدر")
        _task_id, task = self.queue.last_task()
        self.assertIn("لخص الفصل", task["prompt"])


class SoloGreetingTests(unittest.TestCase):
    """In an agent's own bot the greeting is that agent's, never the team roster."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def make(self):
        self.bridge, self.api, self.queue, self.clock = tg_support.bridge_fixture(
            self.dir, rooms=[{"chat_id": CHAT, "agent": "gemini"}])

    def say(self, text, thread_id=None):
        self.api.push(text, thread_id=thread_id)
        self.bridge.poll_once()

    def test_start_introduces_the_agent_and_not_the_team(self):
        self.make()
        self.say("/start")
        text = self.api.last()["text"]
        self.assertIn("Gemini", text)
        self.assertNotIn("@leader", text)
        self.assertNotIn("@perplexity", text)
        self.assertNotIn("القائد", text)

    def test_help_in_a_solo_room_is_about_that_agent_only(self):
        self.make()
        self.say("/help")
        text = self.api.last()["text"]
        self.assertIn("Gemini", text)
        self.assertNotIn("@manus", text)
        self.assertIn("/status", text)

    def test_agents_in_a_solo_room_names_only_this_agent(self):
        self.make()
        self.say("/agents")
        text = self.api.last()["text"]
        self.assertIn("Gemini", text)
        self.assertNotIn("@perplexity", text)

    def test_a_plain_greeting_is_a_task_not_a_roster(self):
        self.make()
        self.say("اهلا")
        self.assertEqual(len(self.queue.tasks), 1)
        self.assertNotIn("@", self.api.last()["text"].split("\n")[0])


class SharedGroupTests(unittest.TestCase):
    """All the agents' bots in one group: every bot sees every message, only the one
    the owner addressed answers, and the others stay silent with the context."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def make(self, bot_username):
        self.bridge, self.api, self.queue, self.clock = tg_support.bridge_fixture(
            self.dir, rooms=[{"chat_id": CHAT, "agent": "gemini", "mode": "group"}])
        self.bridge.bot_username = bot_username
        self.bridge.bot_id = self.api.bot_id
        return self.bridge

    def say(self, text, **kw):
        self.api.push(text, **kw)
        self.bridge.poll_once()

    def test_a_mention_of_this_bot_is_answered(self):
        self.make("Geminiagent001_bot")
        self.say("@Geminiagent001_bot لخص الفصل الأول")
        self.assertEqual(len(self.queue.tasks), 1)
        _id, task = self.queue.last_task()
        self.assertIn("لخص الفصل الأول", task["prompt"])
        # the mention is stripped from the task itself (it stays in the room context)
        self.assertIn("TASK\nلخص الفصل الأول", task["prompt"])

    def test_a_message_for_another_bot_is_left_alone(self):
        self.make("Geminiagent001_bot")
        self.say("@Perplexityagent003_bot دوّر على المصدر")
        self.assertEqual(self.queue.tasks, {})

    def test_an_unaddressed_group_message_gets_no_task(self):
        self.make("Geminiagent001_bot")
        self.say("صباح الخير يا جماعة")
        self.assertEqual(self.queue.tasks, {})

    def test_a_reply_to_this_bot_is_answered(self):
        self.make("Geminiagent001_bot")
        self.say("كمل", reply_to_bot=True)
        self.assertEqual(len(self.queue.tasks), 1)

    def test_the_silent_bot_still_keeps_the_context(self):
        self.make("Geminiagent001_bot")
        self.say("@Perplexityagent003_bot دوّر على دراسة عن النوم")
        self.say("@Geminiagent001_bot لخصها")
        _id, task = self.queue.last_task()
        self.assertIn("دراسة عن النوم", task["prompt"])


GROUP = -1009876543210


class WildcardGroupTests(unittest.TestCase):
    """The shared group is created after the front is deployed, so its chat id is not
    known when the config is written: a group room with chat_id 0 serves whichever
    group the bot is put in, and only the owner can trigger it."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def make(self, allowed_users=None):
        self.bridge, self.api, self.queue, self.clock = tg_support.bridge_fixture(
            self.dir,
            rooms=[{"chat_id": 0, "agent": "gemini", "mode": "group",
                    "allowed_users": allowed_users or []}])
        self.bridge.bot_username = "Geminiagent001_bot"
        self.bridge.bot_id = self.api.bot_id
        return self.bridge

    def test_a_mention_in_an_unknown_group_is_answered_and_the_id_is_logged(self):
        self.make()
        events = []
        self.bridge._logger = lambda event, fields: events.append((event, fields))
        self.api.push("@Geminiagent001_bot لخص الفصل الأول", chat_id=GROUP)
        self.bridge.poll_once()
        self.assertEqual(len(self.queue.tasks), 1)
        seen = [f for e, f in events if e == "group_chat_seen"]
        self.assertTrue(seen)
        self.assertEqual(seen[0]["chat_id"], GROUP)

    def test_a_group_room_limited_to_the_owner_ignores_other_people(self):
        self.make(allowed_users=[1])
        self.api.push("@Geminiagent001_bot لخص الفصل الأول", chat_id=GROUP)
        self.bridge.poll_once()
        self.assertEqual(self.queue.tasks, {})

    def test_chat_id_zero_is_refused_outside_a_group_room(self):
        from orchestrator.telegram.config import ConfigError, _rooms
        with self.assertRaises(ConfigError):
            _rooms([{"chat_id": 0, "agent": "gemini"}])


class LeaderGroupTests(unittest.TestCase):
    """The leader bot in the shared group: it reads everything, answers when the
    owner talks to it or to nobody, hands work over with one @mention, and never
    takes a turn that belongs to another bot."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def make(self, generate=None):
        import json as _json
        if generate is None:
            def generate(prompt):
                return _json.dumps({"action": "dispatch", "agent": "gemini",
                                    "prompt": "لخص الفصل الأول"})
        self.bridge, self.api, self.queue, self.clock = tg_support.bridge_fixture(
            self.dir,
            rooms=[{"chat_id": 0, "agent": "leader", "mode": "group", "leader": True,
                    "allowed_users": [555]}],
            generate=generate)
        self.bridge.bot_username = "InstinctLeaderBot"
        self.bridge.bot_id = self.api.bot_id
        self.bridge.agent_bots = {"gemini": "Geminiagent001_bot",
                                  "perplexity": "Perplexityagent003_bot"}
        return self.bridge

    def test_an_unaddressed_message_is_handed_to_the_right_bot_by_mention(self):
        self.make()
        self.api.push("لخص الفصل الأول", chat_id=GROUP)
        self.bridge.poll_once()
        self.assertEqual(self.queue.tasks, {})
        self.assertEqual(self.api.last()["text"], "@Geminiagent001_bot لخص الفصل الأول")
        self.assertEqual(self.api.last()["chat_id"], GROUP)

    def test_a_message_for_another_bot_is_left_to_that_bot(self):
        self.make()
        self.api.push("@Perplexityagent003_bot دوّر على المصدر", chat_id=GROUP)
        self.bridge.poll_once()
        self.assertEqual(self.api.sent, [])

    def test_the_leader_answers_itself_when_there_is_nothing_to_hand_over(self):
        import json as _json
        self.make(generate=lambda p: _json.dumps({"action": "reply",
                                                  "reply": "خمسة وكلاء"}))
        self.api.push("@InstinctLeaderBot كام وكيل؟", chat_id=GROUP)
        self.bridge.poll_once()
        self.assertEqual(self.api.last()["text"], "خمسة وكلاء")

    def test_a_bot_message_never_gets_the_leader_talking(self):
        self.make()
        self.api.push("أنا خلصت الفصل", chat_id=GROUP, from_bot=True)
        self.bridge.poll_once()
        self.assertEqual(self.api.sent, [])


class HandoffTests(unittest.TestCase):
    """A teammate's bot must pick up the leader's mention, and must not answer a
    bot that is answering it: that would be a loop, not a conversation."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def make(self):
        self.bridge, self.api, self.queue, self.clock = tg_support.bridge_fixture(
            self.dir,
            rooms=[{"chat_id": 0, "agent": "gemini", "mode": "group",
                    "allowed_users": [555]}])
        self.bridge.bot_username = "Geminiagent001_bot"
        self.bridge.bot_id = self.api.bot_id

    def test_a_mention_from_the_leader_bot_is_answered(self):
        self.make()
        self.api.push("@Geminiagent001_bot لخص الفصل الأول", chat_id=GROUP, from_bot=True)
        self.bridge.poll_once()
        self.assertEqual(len(self.queue.tasks), 1)

    def test_a_bot_replying_to_this_bot_is_not_answered(self):
        self.make()
        self.api.push("تمام، خلصت", chat_id=GROUP, from_bot=True, reply_to_bot=True)
        self.bridge.poll_once()
        self.assertEqual(self.queue.tasks, {})


class FailureMessageTests(unittest.TestCase):
    """The room is told a plain sentence, never the provider's own English error."""

    def test_a_quota_wall_reads_as_busy_not_as_an_http_code(self):
        from orchestrator.telegram import render
        text = render.render_result("Gemini", "t1", {
            "status": "failed", "failure_kind": "quota",
            "error": "Gemini API error (HTTP 429, quota): Sorry, too many attempts. "
                     "Please try again in 58231 seconds."})
        self.assertIn("مشغول", text)
        self.assertNotIn("attempts", text)
        self.assertNotIn("429", text)

    def test_an_unknown_kind_still_says_something_useful(self):
        from orchestrator.telegram import render
        text = render.render_result("Gemini", "t1", {"status": "failed",
                                                     "failure_kind": "weird",
                                                     "error": "boom"})
        self.assertIn(render.FAILURE_DEFAULT, text)
        self.assertNotIn("boom", text)
