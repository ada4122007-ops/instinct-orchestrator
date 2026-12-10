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
from test_github_runner import FakeAPI, env, good  # noqa: E402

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
        errors, log = self.publish(api, {"token": "run-a", "ttl_seconds": TTL}, now + 100)
        self.assertEqual(errors, 0)
        self.assertEqual(api.posts(), [], "a run whose claim lapsed must not publish")
        self.assertIn("no longer holds the claim", log)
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
