"""N-10, the four cases the review asked for.

The fix (orchestrator._LeaseKeeper + _renew_other_leases) keeps other attempts'
leases alive while a verifier blocks the tick. The risk in the other direction is
that the same mechanism reaches too far: renewing an attempt whose worker is not
this process, or keeping an expired lease alive forever because no local context
exists. These tests pin both directions.

  1. a local live attempt is renewed;
  2. an attempt with no local context is left to its lease;
  3. an expired foreign lease is recovered by the lease rules, not silently kept;
  4. the original owner cannot resurrect a recovered lease, and a second recovery
     pass does not recover the same task twice.
"""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import orch_support  # noqa: E402,F401
from orch_support import Base  # noqa: E402

from taskcore import StaleAttempt  # noqa: E402


class TestLeaseRenewalScope(Base):
    lease_seconds = 10.0

    def setUp(self):
        Base.setUp(self)
        self.make(max_inflight=2)
        self.runner = self.scripted(caps=["x"], conc=2)

    def dispatch_one(self, payload):
        t = self.submit(payload, requires=["x"])
        self.orch.tick()
        for ctx in self.runner.started:
            if ctx.task_id == t.task_id:
                return t, ctx
        raise AssertionError("task was never dispatched")

    def test_a_local_live_attempt_is_renewed(self):
        t, ctx = self.dispatch_one({"n": "local"})
        before = self.orch.core.get(t.task_id)["lease_expires"]
        self.clk.adv(6.0)                      # past half the lease
        self.orch._renew_other_leases(None, self.clk())
        after = self.orch.core.get(t.task_id)["lease_expires"]
        self.assertGreater(after, before, "a local live attempt must be renewed")

    def test_an_attempt_without_a_local_context_is_left_to_its_lease(self):
        t, ctx = self.dispatch_one({"n": "foreign"})
        before = self.orch.core.get(t.task_id)["lease_expires"]
        self.orch._drop_ctx(ctx.assignment_id)  # adopted/foreign: no local context
        self.clk.adv(6.0)
        self.orch._renew_other_leases(None, self.clk())
        after = self.orch.core.get(t.task_id)["lease_expires"]
        self.assertEqual(after, before,
                         "an attempt with no local context must not be renewed from here")

    def test_an_expired_foreign_lease_is_recovered_by_the_lease_rules(self):
        t, ctx = self.dispatch_one({"n": "expire"})
        self.orch._drop_ctx(ctx.assignment_id)
        self.clk.adv(self.lease_seconds + 1.0)
        recovered = self.orch._recover_expired_leases(self.clk())
        self.assertIn(t.task_id, recovered)
        row = self.orch.core.get(t.task_id)
        self.assertEqual(row["status"], "queued", "an expired lease is requeued, not kept")
        self.assertIsNone(row["lease_expires"], "the lapsed lease must be cleared")
        # the requeued task is claimed again as the next attempt once its backoff passes
        self.clk.adv(60.0)
        self.orch.tick()
        again = [c for c in self.runner.started if c.task_id == t.task_id]
        self.assertEqual(len(again), 2, "the recovered task must be dispatched again")
        self.assertEqual(again[-1].attempt, 2)
        events = self.events(t.task_id, type_="lease_expired")
        self.assertTrue(events, "the recovery must be recorded")
        self.assertEqual(self.orch.store.get_task(t.task_id)["last_failure_kind"],
                         "lease_expired")

    def test_the_original_owner_cannot_resurrect_a_recovered_lease(self):
        t, ctx = self.dispatch_one({"n": "race"})
        old_attempt_id, old_fence = ctx.attempt_id, ctx.fence
        self.orch._drop_ctx(ctx.assignment_id)
        self.clk.adv(self.lease_seconds + 1.0)
        self.orch._recover_expired_leases(self.clk())
        attempts_after_recovery = self.orch.core.get(t.task_id)["attempts"]
        with self.assertRaises(StaleAttempt):
            self.orch.core.heartbeat(t.task_id, old_attempt_id, old_fence)
        # a second pass over the same state must find nothing left to recover
        self.assertEqual(self.orch._recover_expired_leases(self.clk()), [])
        self.assertEqual(self.orch.core.get(t.task_id)["attempts"], attempts_after_recovery)


if __name__ == "__main__":
    unittest.main(verbosity=2)
