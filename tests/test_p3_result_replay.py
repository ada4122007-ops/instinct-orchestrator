"""A result is accepted once for an attempt, and only once.

(task_id, attempt) inside the signed document stops a result being moved to another
attempt. It does not stop the same result being presented twice for the attempt it
belongs to, so the acceptance itself has to be the thing that refuses the second one:
the assignment leaves a live state exactly once, and a refused second submission
changes nothing about the task.
"""
import os
import shutil
import sys
import tempfile
import threading
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import orch_support  # noqa: E402,F401
from orchestrator import models  # noqa: E402
from orchestrator.store import OrchestrationStore, StoreError  # noqa: E402


class ReplayBase(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="orch-replay-")
        self.clk = orch_support.Clock()
        self.store = OrchestrationStore(os.path.join(self.dir, "state.db"), self.clk)
        self.store.put_task(models.TaskSpec({"x": 1}, task_id="t1", created_at=self.clk()))
        self.store.create_assignment("as1", "t1", "w1", state="active",
                                     attempt=1, fence=1)

    def tearDown(self):
        self.store.close()
        shutil.rmtree(self.dir, ignore_errors=True)


class ReplayTests(ReplayBase):
    def test_the_same_result_cannot_be_accepted_twice(self):
        self.store.assignment_transition("as1", models.EXECUTION_DONE, reason="result")
        events = self.store.event_count()
        with self.assertRaises(StoreError):
            self.store.assignment_transition("as1", models.EXECUTION_DONE, reason="result")
        self.assertEqual(self.store.event_count(), events,
                         "the refused second submission wrote an event")
        self.assertEqual(self.store.get_assignment("as1")["state"], models.EXECUTION_DONE)

    def test_a_refused_second_submission_leaves_the_task_alone(self):
        before = dict(self.store.get_task("t1"))
        self.store.assignment_transition("as1", models.FAILED, reason="worker failed")
        mid = dict(self.store.get_task("t1"))
        with self.assertRaises(StoreError):
            self.store.assignment_transition("as1", models.FAILED, reason="worker failed")
        self.assertEqual(dict(self.store.get_task("t1")), mid)
        self.assertIsNotNone(before)  # the task row existed and is still readable

    def test_concurrent_acceptance_accepts_exactly_one(self):
        results = []
        lock = threading.Lock()

        def accept():
            try:
                self.store.assignment_transition("as1", models.EXECUTION_DONE, reason="result")
                with lock:
                    results.append("accepted")
            except StoreError:
                with lock:
                    results.append("refused")

        threads = [threading.Thread(target=accept) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(10)
        self.assertEqual(sorted(results), ["accepted", "refused"], results)
        self.assertEqual(self.store.get_assignment("as1")["state"], models.EXECUTION_DONE)

    def test_a_result_presented_after_the_attempt_is_settled_is_refused(self):
        # The path a real attempt takes: result, verification, verdict. Once the
        # attempt is settled, another result for it has nowhere to go.
        self.store.assignment_transition("as1", models.EXECUTION_DONE, reason="first result")
        self.store.assignment_transition("as1", models.VERIFYING, reason="verifying")
        self.store.assignment_transition("as1", models.VERIFIED, reason="verified")
        with self.assertRaises(StoreError):
            self.store.assignment_transition("as1", models.EXECUTION_DONE, reason="second result")
        self.assertEqual(self.store.get_assignment("as1")["state"], models.VERIFIED)


if __name__ == "__main__":
    unittest.main()
