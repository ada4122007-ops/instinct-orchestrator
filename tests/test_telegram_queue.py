"""Both doors to the queue behave the same way, and a duplicate is refused before it
can run twice."""
import json
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import tg_support  # noqa: E402

from orchestrator.telegram import queue as queue_mod  # noqa: E402


class InboxQueueTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.q = queue_mod.InboxQueue(self.dir)

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def path(self, *parts):
        return os.path.join(self.dir, *parts)

    def test_submit_writes_the_documented_document(self):
        self.q.submit("tg_1_2_gemini", "لخص المحاضرة", requires=["llm"], max_attempts=3)
        doc = tg_support.read_json(self.path("inbox", "tg_1_2_gemini.json"))
        self.assertEqual(doc["id"], "tg_1_2_gemini")
        self.assertEqual(doc["prompt"], "لخص المحاضرة")
        self.assertEqual(doc["requires"], ["llm"])
        self.assertEqual(doc["max_attempts"], 3)

    def test_an_effect_travels_with_the_task(self):
        self.q.submit("t1", "ابعت الإيميل", requires=["llm"],
                      effect={"kind": "email", "target": "someone@example.com"})
        doc = tg_support.read_json(self.path("inbox", "t1.json"))
        self.assertEqual(doc["effect"]["kind"], "email")

    def test_a_second_submission_of_the_same_id_is_refused(self):
        self.q.submit("t1", "أول مرة")
        with self.assertRaises(queue_mod.QueueError) as ctx:
            self.q.submit("t1", "تاني مرة")
        self.assertEqual(ctx.exception.kind, "duplicate")
        doc = tg_support.read_json(self.path("inbox", "t1.json"))
        self.assertEqual(doc["prompt"], "أول مرة")

    def test_a_task_already_accepted_is_still_a_duplicate(self):
        self.q.submit("t1", "أول مرة")
        os.makedirs(self.path("inbox", "accepted"), exist_ok=True)
        os.replace(self.path("inbox", "t1.json"), self.path("inbox", "accepted", "t1.json"))
        with self.assertRaises(queue_mod.QueueError):
            self.q.submit("t1", "تاني مرة")

    def test_a_bad_id_is_refused(self):
        with self.assertRaises(queue_mod.QueueError):
            self.q.submit("../../etc/passwd", "x")

    def test_an_empty_prompt_is_refused(self):
        with self.assertRaises(queue_mod.QueueError):
            self.q.submit("t1", "   ")

    def test_status_walks_from_waiting_to_a_result(self):
        self.q.submit("t1", "x")
        self.assertEqual(self.q.status("t1")["state"], "waiting")
        os.makedirs(self.path("inbox", "accepted"), exist_ok=True)
        os.replace(self.path("inbox", "t1.json"), self.path("inbox", "accepted", "t1.json"))
        self.assertEqual(self.q.status("t1")["state"], "accepted")
        self.assertFalse(self.q.status("t1")["terminal"])
        os.makedirs(self.path("results"), exist_ok=True)
        with open(self.path("results", "t1.json"), "w") as f:
            json.dump({"id": "t1", "status": "completed", "output": {"answer": "42"}}, f)
        status = self.q.status("t1")
        self.assertTrue(status["terminal"])
        self.assertEqual(status["result"]["output"]["answer"], "42")

    def test_a_rejected_task_reports_the_services_reason(self):
        self.q.submit("t1", "x")
        os.makedirs(self.path("inbox", "rejected"), exist_ok=True)
        os.replace(self.path("inbox", "t1.json"), self.path("inbox", "rejected", "t1.json"))
        with open(self.path("inbox", "rejected", "t1.json.reason"), "w") as f:
            json.dump({"reason": "effect not authorized: email on x"}, f)
        status = self.q.status("t1")
        self.assertTrue(status["terminal"])
        self.assertEqual(status["state"], "rejected")
        self.assertIn("effect not authorized", status["reason"])

    def test_an_unknown_task_is_unknown(self):
        self.assertEqual(self.q.status("nope")["state"], "unknown")

    def test_cancel_is_honestly_unsupported(self):
        self.assertFalse(self.q.can_cancel())
        self.assertFalse(self.q.cancel("t1"))


class FakeHttp(object):
    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = []

    def __call__(self, method, url, payload, timeout):
        self.calls.append({"method": method, "url": url, "payload": payload})
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


class HttpQueueTests(unittest.TestCase):
    def test_submit_posts_the_task(self):
        opener = FakeHttp([{"id": "t1", "state": "submitted"}])
        q = queue_mod.HttpQueue("http://127.0.0.1:8765", token="abc", opener=opener)
        q.submit("t1", "اشرح", requires=["gemini"])
        self.assertEqual(opener.calls[0]["method"], "POST")
        self.assertEqual(opener.calls[0]["payload"]["requires"], ["gemini"])
        self.assertTrue(opener.calls[0]["url"].endswith("/tasks"))

    def test_a_completed_status_is_terminal(self):
        opener = FakeHttp([{"id": "t1", "status": "completed", "attempts": 1}])
        q = queue_mod.HttpQueue("http://x", token="abc", opener=opener)
        status = q.status("t1")
        self.assertTrue(status["terminal"])
        self.assertEqual(status["state"], "completed")

    def test_a_404_status_is_unknown_not_an_exception(self):
        opener = FakeHttp([queue_mod.QueueError("no such task", kind="http_404")])
        q = queue_mod.HttpQueue("http://x", token="abc", opener=opener)
        self.assertEqual(q.status("t1")["state"], "unknown")

    def test_a_404_result_is_none(self):
        opener = FakeHttp([queue_mod.QueueError("no result yet", kind="http_404")])
        q = queue_mod.HttpQueue("http://x", token="abc", opener=opener)
        self.assertIsNone(q.result("t1"))

    def test_cancel_is_supported_here(self):
        opener = FakeHttp([{"id": "t1", "state": "cancel_requested"}])
        q = queue_mod.HttpQueue("http://x", token="abc", opener=opener)
        self.assertTrue(q.can_cancel())
        self.assertTrue(q.cancel("t1"))

    def test_a_missing_token_is_refused(self):
        with self.assertRaises(queue_mod.QueueError):
            queue_mod.HttpQueue("http://x", token="")


if __name__ == "__main__":
    unittest.main()
