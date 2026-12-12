"""The room, end to end, with a bot and a queue that stay in this process.

These are the behaviours a person would notice if they broke: work is taken once,
the answer comes back to the message that asked for it, a failure is not dressed up
as an answer, and a change outside the system waits for a yes.
"""
import json
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import tg_support  # noqa: E402

from orchestrator.telegram import bridge as bridge_mod  # noqa: E402
from orchestrator.telegram.queue import QueueError  # noqa: E402

CHAT = -1005706228906


def dispatch_to(agent="gemini", prompt=None):
    def generate(text):
        return json.dumps({"action": "dispatch", "agent": agent,
                           "prompt": prompt or "المهمة"})
    return generate


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def make(self, **kw):
        self.bridge, self.api, self.queue, self.clock = tg_support.bridge_fixture(
            self.dir, **kw)
        return self.bridge

    def say(self, text, **kw):
        update = self.api.push(text, **kw)
        self.bridge.poll_once()
        return update


class DispatchTests(Base):
    def test_a_mention_creates_one_task_and_one_ack(self):
        self.make()
        self.say("@gemini لخص المحاضرة")
        self.assertEqual(len(self.queue.tasks), 1)
        task_id, task = self.queue.last_task()
        self.assertEqual(task["requires"], ["llm"])
        self.assertEqual(len(self.api.sent), 1)
        self.assertIn(task_id, self.api.last()["text"])
        self.assertIn("Gemini", self.api.last()["text"])

    def test_the_task_carries_the_agents_soul_and_the_request(self):
        self.make()
        self.say("@gemini لخص المحاضرة")
        _, task = self.queue.last_task()
        self.assertIn("لخص المحاضرة", task["prompt"])
        self.assertIn("Gemini", task["prompt"])
        self.assertIn("TASK", task["prompt"])

    def test_the_answer_comes_back_to_the_message_that_asked(self):
        self.make()
        update = self.say("@gemini ٧×٨")
        task_id, _ = self.queue.last_task()
        self.queue.complete(task_id, "56")
        self.bridge.poll_once()
        answer = self.api.last()
        self.assertIn("56", answer["text"])
        self.assertEqual(answer["reply_to"], update["message"]["message_id"])
        self.assertIn("Gemini", answer["text"])
        self.assertEqual(self.bridge.state.pending, {})

    def test_a_verified_answer_says_it_was_verified(self):
        self.make()
        self.say("@gemini ٧×٨")
        task_id, _ = self.queue.last_task()
        self.queue.complete(task_id, "56")
        self.bridge.poll_once()
        self.assertIn("اتحقق", self.api.last()["text"])

    def test_a_failure_is_reported_as_a_failure_not_an_answer(self):
        self.make()
        events = []
        self.bridge._logger = lambda event, fields: events.append((event, fields))
        self.say("@gemini ٧×٨")
        task_id, _ = self.queue.last_task()
        self.queue.fail(task_id, kind="permanent", error="the worker gave up")
        self.bridge.poll_once()
        text = self.api.last()["text"]
        self.assertIn("فشلت", text)
        # the room gets a plain sentence; the raw error goes to the log, not the chat
        self.assertNotIn("the worker gave up", text)
        self.assertNotIn("permanent", text)
        answered = [f for e, f in events if e == "answered"]
        self.assertEqual(answered[-1]["error"], "the worker gave up")
        self.assertEqual(answered[-1]["failure_kind"], "permanent")

    def test_a_refused_task_reports_the_services_reason(self):
        self.make()
        self.say("@gemini ٧×٨")
        task_id, _ = self.queue.last_task()
        self.queue.reject(task_id, "effect not authorized: email on x@example.com")
        self.bridge.poll_once()
        self.assertIn("effect not authorized", self.api.last()["text"])

    def test_two_mentions_are_two_tasks(self):
        self.make()
        self.say("@gemini لخص @perplexity دوّر")
        self.assertEqual(len(self.queue.tasks), 2)
        agents = sorted(t["requires"][0] for t in self.queue.tasks.values())
        self.assertEqual(agents, ["llm", "llm"])
        ids = list(self.queue.tasks)
        self.assertTrue(any(i.endswith("_gemini") for i in ids))
        self.assertTrue(any(i.endswith("_perplexity") for i in ids))

    def test_a_served_agent_gets_the_task_queued(self):
        # Manus is served now (the read-only web agent), so the room queues the work
        # instead of saying nothing can run it.
        self.make()
        self.say("@manus اعمل كل حاجة")
        task_id, task = self.queue.last_task()
        self.assertTrue(task_id.endswith("_manus"))
        self.assertIn("اعمل كل حاجة", task["prompt"])

    def test_the_same_message_delivered_twice_is_one_task(self):
        self.make()
        update = self.api.push("@gemini لخص")
        self.bridge.poll_once()
        self.bridge.poll_once()          # Telegram redelivers the same update
        self.assertEqual(len(self.queue.tasks), 1)
        self.assertEqual(len(self.api.sent), 1)
        self.assertEqual(update["update_id"], self.bridge.state.offset - 1)

    def test_a_task_id_is_legal_and_derived_from_the_message(self):
        tid = bridge_mod.task_id_for(-1005706228906, 42, "gemini")
        self.assertTrue(tid.startswith("tg_1005706228906_42_gemini"))

    def test_an_empty_task_is_not_queued(self):
        self.make()
        self.say("/task @gemini")
        self.assertEqual(self.queue.tasks, {})
        self.assertIn("اكتب المهمة", self.api.last()["text"])

    def test_the_pending_cap_refuses_new_work_instead_of_losing_it(self):
        self.make()
        for i in range(5):
            self.say("@gemini مهمة %d" % i, message_id=100 + i)
        self.assertEqual(len(self.queue.tasks), 5)
        self.say("@gemini مهمة زيادة", message_id=200)
        self.assertEqual(len(self.queue.tasks), 5)
        self.assertIn("مهمة شغالة", self.api.last()["text"])


class GuardTests(Base):
    def test_another_room_is_never_answered(self):
        self.make()
        self.say("@gemini لخص", chat_id=-1009999999999)
        self.assertEqual(self.queue.tasks, {})
        self.assertEqual(self.api.sent, [])

    def test_another_person_in_the_room_cannot_command_the_bot(self):
        self.make()
        self.say("@gemini لخص", user_id=999)
        self.assertEqual(self.queue.tasks, {})
        self.assertEqual(self.api.sent, [])

    def test_a_bot_cannot_command_the_bot(self):
        self.make()
        self.say("@gemini لخص", from_bot=True)
        self.assertEqual(self.queue.tasks, {})

    def test_an_unaddressed_message_in_the_group_is_left_alone(self):
        self.make()
        self.say("المحاضرة الجديدة صعبة")
        self.assertEqual(self.queue.tasks, {})
        self.assertEqual(self.api.sent, [])

    def test_a_reply_to_the_bot_reaches_the_leader_and_queues_nothing(self):
        # The owner's rule (2026-12-12): the leader answers; it does not send the work
        # to an agent he did not name.
        self.make(generate=dispatch_to("perplexity"))
        self.say("دوّر على حكم", reply_to_bot=True)
        self.assertEqual(self.queue.tasks, {})
        self.assertIn("Perplexity", self.api.last()["text"])

    def test_a_private_chat_works_without_a_mention(self):
        # A DM reaches the leader without an @, and the leader answers it itself.
        self.make(addressed_only=False)
        self.say("لخص المحاضرة", chat_type="private")
        self.assertEqual(self.queue.tasks, {})
        self.assertEqual(len(self.api.sent), 1)


class LeaderTests(Base):
    def test_a_reply_decision_queues_nothing(self):
        self.make(generate=lambda p: json.dumps({"action": "reply", "reply": "الفريق خمسة"}))
        self.say("كام واحد في الفريق؟", reply_to_bot=True)
        self.assertEqual(self.queue.tasks, {})
        self.assertIn("الفريق خمسة", self.api.last()["text"])

    def test_a_leader_without_a_model_queues_nothing_and_says_where_to_send_it(self):
        self.make()
        self.say("لخص المحاضرة", reply_to_bot=True)
        self.assertEqual(self.queue.tasks, {})
        self.assertIn("ابعتها له بنفسك", self.api.last()["text"])

    def test_a_dispatch_decision_queues_nothing(self):
        # The owner's rule (2026-12-12): the leader answers, it does not hand work to
        # an agent on its own judgement.
        self.make(generate=dispatch_to("perplexity"))
        self.say("دوّر على حكم الشريعة في البيتكوين", reply_to_bot=True)
        self.assertEqual(self.queue.tasks, {})
        self.assertIn("ابعتها له بنفسك", self.api.last()["text"])

    def test_the_agent_the_owner_names_gets_the_task(self):
        self.make(generate=dispatch_to("perplexity"))
        self.say("@perplexity دوّر على حكم الشريعة في البيتكوين", reply_to_bot=True)
        task_id, _ = self.queue.last_task()
        self.assertTrue(task_id.endswith("_perplexity"))


class EffectTests(Base):
    def staged(self):
        return self.make(generate=lambda p: json.dumps({
            "action": "propose_effect", "kind": "email", "target": "moaz@example.com",
            "prompt": "ابعت الملخص على إيميل معاذ", "agent": "gemini",
            "reply": "المهمة جاهزة بس محتاجة تأكيدك"}))

    def test_an_effect_is_staged_and_not_submitted(self):
        self.staged()
        self.say("ابعت الملخص لمعاذ على الإيميل", reply_to_bot=True)
        self.assertEqual(self.queue.tasks, {})
        self.assertIn("email", self.api.last()["text"])
        self.assertIn("moaz@example.com", self.api.last()["text"])
        self.assertIn(str(CHAT), self.bridge.state.staged)

    def test_yes_submits_it_with_the_effect_recorded(self):
        self.staged()
        self.say("ابعت الملخص لمعاذ على الإيميل", reply_to_bot=True)
        self.say("نعم", message_id=777)
        task_id, task = self.queue.last_task()
        self.assertEqual(task["effect"], {"kind": "email", "target": "moaz@example.com"})
        self.assertIn("_fx", task_id)
        self.assertEqual(self.bridge.state.staged, {})

    def test_no_clears_it_and_nothing_is_submitted(self):
        self.staged()
        self.say("ابعت الملخص لمعاذ", reply_to_bot=True)
        self.say("لا", message_id=778)
        self.assertEqual(self.queue.tasks, {})
        self.assertEqual(self.bridge.state.staged, {})
        self.assertIn("اتنفذت", self.api.last()["text"])

    def test_a_yes_with_nothing_staged_says_so(self):
        self.make()
        self.say("نعم")
        self.assertEqual(self.queue.tasks, {})
        self.assertIn("مفيش حاجة", self.api.last()["text"])

    def test_the_effect_task_id_comes_from_the_request_not_the_approval(self):
        self.staged()
        update = self.say("ابعت الملخص لمعاذ", reply_to_bot=True)
        self.say("نعم", message_id=790)
        task_id, _ = self.queue.last_task()
        self.assertIn("_%d_" % update["message"]["message_id"], task_id)

    def test_a_second_yes_cannot_submit_the_same_effect_twice(self):
        self.staged()
        update = self.say("ابعت الملخص لمعاذ", reply_to_bot=True)
        self.say("نعم", message_id=791)
        # the state file still says a yes is pending (a crash between submit and save)
        self.bridge.state.staged[str(CHAT)] = {"agent": "gemini",
                                               "prompt": "ابعت الملخص لمعاذ",
                                               "effect": {"kind": "email",
                                                          "target": "moaz@example.com"},
                                               "message_id": update["message"]["message_id"]}
        self.say("نعم", message_id=792)
        effects = [t for t in self.queue.tasks.values() if t["effect"]]
        self.assertEqual(len(effects), 1)
        self.assertIn("اتسجلت قبل كده", self.api.last()["text"])

    def test_a_staged_effect_does_not_survive_as_a_different_chat_s_approval(self):
        self.staged()
        self.say("ابعت الملخص لمعاذ", reply_to_bot=True)
        # A yes from a room that never staged anything must not fire this one.
        self.bridge.state.staged.pop(str(CHAT))
        self.say("نعم", message_id=779)
        self.assertEqual(self.queue.tasks, {})


class CommandTests(Base):
    def test_help_lists_the_team(self):
        self.make()
        self.say("/help")
        text = self.api.last()["text"]
        self.assertIn("@gemini", text)
        self.assertIn("/status", text)

    def test_agents_lists_the_team(self):
        self.make()
        self.say("/agents")
        self.assertIn("@chatgpt", self.api.last()["text"])

    def test_id_reports_the_chat_and_the_user(self):
        self.make()
        self.say("/id")
        text = self.api.last()["text"]
        self.assertIn(str(CHAT), text)
        self.assertIn("555", text)

    def test_status_without_a_service_says_so(self):
        self.make()
        self.say("/status")
        self.assertIn("مش مربوطة", self.api.last()["text"])

    def test_status_renders_the_services_view(self):
        self.make()
        self.bridge._status_fn = lambda: {"service": {"alive": True, "state": "running"},
                                          "queue_depth": 2, "completed": 7, "failed": 1,
                                          "failure_kinds": {"permanent": 1}}
        self.say("/status")
        text = self.api.last()["text"]
        self.assertIn("شغال", text)
        self.assertIn("completed: 7", text)

    def test_result_shows_a_finished_task(self):
        self.make()
        self.say("@gemini ٧×٨")
        task_id, _ = self.queue.last_task()
        self.queue.complete(task_id, "56")
        self.say("/result %s" % task_id, message_id=999)
        self.assertIn("56", self.api.last()["text"])

    def test_result_without_a_result_says_which_state(self):
        self.make()
        self.say("/result tg_nope")
        self.assertIn("مفيش نتيجة", self.api.last()["text"])

    def test_cancel_explains_that_the_inbox_has_no_cancel(self):
        self.make()
        self.say("/cancel tg_1_2_gemini")
        self.assertIn("HTTP", self.api.last()["text"])

    def test_queue_lists_this_chat_s_work(self):
        self.make()
        self.say("@gemini لخص")
        self.say("/queue", message_id=321)
        self.assertIn("gemini", self.api.last()["text"])


class LifecycleTests(Base):
    def test_a_slow_task_gets_one_stall_notice(self):
        self.make()
        self.say("@gemini لخص")
        self.clock.advance(90)
        self.bridge.poll_once()
        notices = [t for t in self.api.texts() if "لسه شغالة" in t]
        self.assertEqual(len(notices), 1)
        self.clock.advance(60)
        self.bridge.poll_once()
        notices = [t for t in self.api.texts() if "لسه شغالة" in t]
        self.assertEqual(len(notices), 1)

    def test_a_task_that_never_finishes_is_closed_with_a_notice(self):
        self.make()
        self.say("@gemini لخص")
        self.clock.advance(700)
        self.bridge.poll_once()
        self.assertIn("عدّت", self.api.last()["text"])
        self.assertEqual(self.bridge.state.pending, {})

    def test_pending_work_survives_a_restart(self):
        self.make()
        self.say("@gemini لخص")
        task_id, _ = self.queue.last_task()
        # a new bridge, same state file and queue: a restart of the front
        bridge2, api2, queue2, clock2 = tg_support.bridge_fixture(
            self.dir, queue=self.queue, api=self.api)
        self.assertIn(task_id, bridge2.state.pending)
        self.queue.complete(task_id, "الملخص جاهز")
        bridge2.poll_once()
        self.assertIn("الملخص جاهز", self.api.last()["text"])
        self.assertEqual(bridge2.state.pending, {})

    def test_the_offset_is_saved_so_a_restart_does_not_replay(self):
        self.make()
        self.say("@gemini لخص")
        offset = self.bridge.state.offset
        saved = tg_support.read_json(os.path.join(self.dir, "state.json"))
        self.assertEqual(saved["offset"], offset)
        bridge2, _, _, _ = tg_support.bridge_fixture(self.dir, queue=self.queue,
                                                     api=self.api)
        self.assertEqual(bridge2.state.offset, offset)

    def test_a_send_failure_does_not_kill_the_loop(self):
        self.make()
        self.api.fail_sends = 1
        self.say("@gemini لخص")
        self.assertEqual(len(self.queue.tasks), 1)   # the task is still taken

    def test_a_secret_in_an_answer_is_scrubbed_before_it_is_sent(self):
        self.make()
        self.bridge.secrets = ["supersecretvalue"]
        self.say("@gemini لخص")
        task_id, _ = self.queue.last_task()
        self.queue.complete(task_id, "المفتاح supersecretvalue خلص")
        self.bridge.poll_once()
        self.assertNotIn("supersecretvalue", self.api.last()["text"])
        self.assertIn("<secret>", self.api.last()["text"])

    def test_a_submit_failure_is_reported_and_not_remembered_as_pending(self):
        self.make()
        self.queue.fail_next = QueueError("cannot write the task file: disk full")
        self.say("@gemini لخص")
        self.assertEqual(self.bridge.state.pending, {})
        self.assertIn("مقدرتش", self.api.last()["text"])

    def test_stop_ends_the_loop(self):
        self.make()
        self.bridge.stop()
        self.assertTrue(self.bridge.stopping)


if __name__ == "__main__":
    unittest.main()

class SentLogTests(unittest.TestCase):
    """Every message the room sends is in its own log, with the id Telegram gave it."""

    def test_a_reply_is_logged_with_its_message_id_and_text(self):
        import tempfile, shutil, json, os, sys
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import tg_support
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        bridge, api, queue, clock = tg_support.bridge_fixture(tmp)
        rows = []
        bridge._logger = lambda event, fields: rows.append(dict(fields, event=event))
        bridge._say(-1005706228906, "السلام عليكم ورحمة الله", reply_to=93)
        sent = [r for r in rows if r.get("event") == "sent"]
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0]["reply_to"], 93)
        self.assertEqual(sent[0]["text"], "السلام عليكم ورحمة الله")
        self.assertIsNotNone(sent[0]["message_id"])
        self.assertEqual(sent[0]["message_id"], api.sent[-1]["message_id"])
