"""O-02: the claim on an issue is a lease, and a lease has to be kept alive.

The runner stops a second run from taking an issue by posting a claim comment that
carries an expiry instant, and re-reading the comments to see whose claim is oldest.
That closes the simultaneous-start race, but it left two holes:

* the claim was never refreshed, so an issue that takes longer than the TTL (20
  minutes by default) lost its claim while the first run was still working, and the
  next run took the same issue;
* nothing checked ownership before publishing, so a run that had lost its claim still
  posted its answer.

Both are closed here: a keeper refreshes the claim while the run works, and publishing
re-reads the claim and refuses when this run no longer holds it.

This is a lease, not a lock. GitHub has no compare-and-set on a comment, so the
guarantee is "a live claim is refreshed and a lapsed one is not trusted", never
"exactly one writer at every instant". That limit is stated in the runner and in
docs/o2-claim-lease.md.
"""
import json
import os
import sys
import threading
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import orch_support  # noqa: E402,F401
from orch_support import Base  # noqa: E402
from test_github_runner import FakeAPI, env, good
from orchestrator.modelclient import MockModelClient  # noqa: E402

from orchestrator import github_runner as gr  # noqa: E402

TTL = 60.0


def claims_for(api, token, numbers, ids):
    return {"api": api, "ids": dict(zip(numbers, ids)), "done": set(),
            "lock": threading.Lock()}


class TestTheClaimIsALease(Base):
    def post_claim(self, api, number, token, at, ttl_minutes=20):
        return api.post_comment(number, gr.claim_comment(number, token, at, ttl_minutes))["id"]

    def test_a_refreshed_claim_is_still_owned_after_the_ttl(self):
        api = FakeAPI()
        api.add(1)
        now = [1000.0]
        cid = self.post_claim(api, 1, "run-a", now[0])
        claims = claims_for(api, "run-a", [1], [cid])
        keeper = gr._ClaimKeeper(api, claims, "run-a", TTL, lambda *_: None,
                                 interval=1, clock=lambda: now[0])
        now[0] += 50
        keeper.renew_once()
        now[0] += 50          # 100s after the original claim, 50s after the refresh
        self.assertEqual(gr.active_claim_owner(api.comments(1), 1, now[0], TTL), "run-a")

    def test_an_unrefreshed_claim_is_not_trusted_after_the_ttl(self):
        """The baseline the keeper exists for: without a refresh the claim lapses."""
        api = FakeAPI()
        api.add(1)
        now = [1000.0]
        self.post_claim(api, 1, "run-a", now[0])
        self.assertEqual(gr.active_claim_owner(api.comments(1), 1, now[0] + 50, TTL), "run-a")
        self.assertIsNone(gr.active_claim_owner(api.comments(1), 1, now[0] + 100, TTL))

    def test_the_refresh_edits_the_same_comment(self):
        api = FakeAPI()
        api.add(1)
        now = [1000.0]
        cid = self.post_claim(api, 1, "run-a", now[0])
        claims = claims_for(api, "run-a", [1], [cid])
        gr._ClaimKeeper(api, claims, "run-a", TTL, lambda *_: None,
                        interval=1, clock=lambda: now[0]).renew_once()
        self.assertEqual(len(api.comments(1)), 1, "the refresh must not add a comment")
        self.assertIn("at=%d" % int(now[0]), api.comments(1)[0]["body"])

    def test_an_expired_claim_is_not_revived(self):
        api = FakeAPI()
        api.add(1)
        cid = self.post_claim(api, 1, "run-a", 1000)
        keeper = gr._ClaimKeeper(api, claims_for(api, "run-a", [1], [cid]),
                                 "run-a", TTL, lambda *_: None, clock=lambda: 1060)
        keeper.renew_once()
        self.assertIn(1, keeper.failed)
        self.assertNotIn(("edit", cid), api.calls)

    def test_a_finished_issue_is_not_refreshed(self):
        api = FakeAPI()
        api.add(1)
        now = [1000.0]
        cid = self.post_claim(api, 1, "run-a", now[0])
        claims = claims_for(api, "run-a", [1], [cid])
        claims["done"].add(1)
        gr._ClaimKeeper(api, claims, "run-a", TTL, lambda *_: None,
                        interval=1, clock=lambda: now[0]).renew_once()
        self.assertNotIn(("edit", cid), api.calls)


class TestPublishingChecksOwnership(Base):
    def result(self):
        return {"status": "completed", "answer": "42", "verified": True}

    def publish(self, api, claim, now):
        lines = []
        with mock.patch.object(gr.time, "time", lambda: now):
            errors = gr._publish(api, 1, self.result(), "mock", lines.append, claim=claim)
        return errors, "\n".join(lines)

    def test_a_failed_refresh_leaves_nothing_publishable(self):
        """A refresh that cannot land means the claim lapses: the result is dropped."""
        api = FakeAPI()
        api.add(1)
        api.fail_edit = True
        now = 1000.0
        cid = api.post_comment(1, gr.claim_comment(1, "run-a", now, 20))["id"]
        claims = claims_for(api, "run-a", [1], [cid])
        keeper = gr._ClaimKeeper(api, claims, "run-a", TTL, lambda *_: None,
                                 interval=1, clock=lambda: now)
        keeper.renew_once()
        self.assertIn(1, keeper.failed)
        with mock.patch.object(gr.time, "time", return_value=now + 10):
            errors = keeper.publish(1, self.result(), "mock", 0, 3, 0)
        self.assertEqual(errors, 1)
        self.assertEqual(api.posts(), [], "a failed renewal blocks publication before expiry")
        api.fail_edit = False
        keeper.renew_once()
        self.assertEqual(api.calls.count(("edit", cid)), 1)
        self.assertEqual(api.issues[1]["state"], "open")

    def test_a_run_that_lost_the_claim_publishes_nothing(self):
        api = FakeAPI()
        api.add(1)
        now = 1000.0
        api.post_comment(1, gr.claim_comment(1, "run-a", now, 20))
        api.post_comment(1, gr.claim_comment(1, "run-b", now + 90, 20))
        errors, log = self.publish(api, {"token": "run-a", "ttl_seconds": TTL}, now + 100)
        self.assertEqual(errors, 0)
        self.assertEqual(api.posts(), [])
        self.assertIn("run-b", log)

    def test_the_holder_of_a_live_claim_still_publishes(self):
        api = FakeAPI()
        api.add(1)
        now = 1000.0
        api.post_comment(1, gr.claim_comment(1, "run-a", now, 20))
        errors, log = self.publish(api, {"token": "run-a", "ttl_seconds": TTL}, now + 10)
        self.assertEqual(errors, 0)
        self.assertEqual(len(api.posts()), 1)
        self.assertEqual(api.issues[1]["state"], "closed")


class TestTwoRunsOnOneIssue(Base):
    def test_the_second_run_does_not_work_on_a_claimed_issue(self):
        api = FakeAPI()
        api.add(1)
        api.post_comment(1, gr.claim_comment(1, "other-run", 1000.0, 20))
        lines = []
        with mock.patch.object(gr.time, "time", lambda: 1010.0):
            rc = gr.run(env(), api=api, client=good(), out=lines.append)
        log = "\n".join(lines)
        self.assertEqual(rc, 0, log)
        self.assertEqual(api.posts(), [], "the second run must not answer a claimed issue")
        self.assertIn("another run", log)

    def test_two_full_runs_overlap_and_only_one_publishes(self):
        from concurrent.futures import ThreadPoolExecutor

        api = FakeAPI()
        api.add(1)
        working = threading.Event()
        finish = threading.Event()
        lines_a, lines_b = [], []

        def complete(_):
            working.set()
            if not finish.wait(8):
                raise RuntimeError("test did not release first run")
            return json.dumps({"answer": "from A"})

        a = MockModelClient(complete)
        b = good("from B")
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(gr.run, env(), api=api, client=a, out=lines_a.append)
            try:
                self.assertTrue(working.wait(5), lines_a)
                second = pool.submit(gr.run, env(), api=api, client=b, out=lines_b.append)
                self.assertEqual(second.result(timeout=5), 0, lines_b)
                self.assertFalse(first.done())
                self.assertEqual(b.calls, [])
                self.assertEqual(api.posts(), [])
            finally:
                finish.set()
            self.assertEqual(first.result(timeout=5), 0, lines_a)
        self.assertEqual(api.posts(), [("post", 1)])
        self.assertEqual(api.issues[1]["state"], "closed")
        self.assertIn("from A", api.comments_by[1][0]["body"])

    def test_both_runs_read_unclaimed_before_either_claims(self):
        from concurrent.futures import ThreadPoolExecutor

        class SimultaneousAPI(FakeAPI):
            def __init__(self):
                super().__init__()
                self.gate = threading.Barrier(2, timeout=5)
                self.write_lock = threading.Lock()

            def post_comment(self, number, body):
                is_claim = gr.CLAIM_RE.match(body)
                if is_claim:
                    self.gate.wait()
                with self.write_lock:
                    return super().post_comment(number, body)

        api = SimultaneousAPI()
        api.add(1)
        clients = [good("from A"), good("from B")]
        logs = [[], []]
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(gr.run, env(), api=api, client=c, out=log.append)
                       for c, log in zip(clients, logs)]
            self.assertEqual([f.result(timeout=10) for f in futures], [0, 0], logs)
        self.assertEqual(sum(len(c.calls) for c in clients), 1)
        self.assertEqual(api.posts(), [("post", 1)])
        self.assertEqual(api.issues[1]["state"], "closed")

    def test_a_finished_issue_is_not_answered_twice(self):
        api = FakeAPI()
        api.add(1)
        first = []
        self.assertEqual(gr.run(env(), api=api, client=good(), out=first.append), 0)
        posts = len(api.posts())
        self.assertEqual(posts, 1)
        second = []
        self.assertEqual(gr.run(env(), api=api, client=good(), out=second.append), 0)
        self.assertEqual(len(api.posts()), posts, "a second run posted another answer")
        self.assertEqual(api.issues[1]["state"], "closed")
        self.assertIn("nothing to do", "\n".join(second))


if __name__ == "__main__":
    unittest.main()
