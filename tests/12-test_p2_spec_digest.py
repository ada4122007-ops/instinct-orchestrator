"""Spec identity: a task runs and verifies under the spec version that was approved.

The gap this closes: the orchestrator read a task's spec once to dispatch it and
again to verify the result, with nothing tying the two reads to the same version.
A spec edited in between would be executed and verified under terms nobody
approved, and nothing recorded the difference.

The digest covers the fields that decide what a worker must do and what counts as
acceptable (orchestrator/specdigest.py). Scheduling-only and bookkeeping fields
stay outside it, so changing them never invalidates a result.
"""
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import orch_support  # noqa: E402,F401
from orch_support import Base  # noqa: E402

from orchestrator import models, specdigest  # noqa: E402
from orchestrator import store as store_mod  # noqa: E402
from orchestrator.store import OrchestrationStore  # noqa: E402


class TestCanonicalDigest(unittest.TestCase):
    def spec(self, payload=None, **kw):
        return models.TaskSpec({} if payload is None else payload, **kw)

    def test_key_order_does_not_change_the_digest(self):
        s = self.spec()
        self.assertEqual(specdigest.digest(s, {"a": 1, "b": 2}),
                         specdigest.digest(s, {"b": 2, "a": 1}))

    def test_an_integral_float_hashes_like_the_int(self):
        s = self.spec()
        self.assertEqual(specdigest.digest(s, {"n": 3}),
                         specdigest.digest(s, {"n": 3.0}))

    def test_a_governing_field_changes_the_digest(self):
        a = self.spec(acceptance={"name": "x"})
        b = self.spec(acceptance={"name": "y"})
        self.assertNotEqual(specdigest.digest(a, {}), specdigest.digest(b, {}))
        self.assertNotEqual(specdigest.digest(self.spec(), {}),
                            specdigest.digest(self.spec(max_attempts=5), {}))

    def test_scheduling_and_bookkeeping_fields_do_not(self):
        a = self.spec(priority=0, idem_key="k1")
        b = self.spec(priority=5, idem_key="k2", meta={"note": "changed"})
        b.created_at = 99.0
        self.assertEqual(specdigest.digest(a, {}), specdigest.digest(b, {}))

    def test_a_payload_change_changes_the_digest(self):
        s = self.spec()
        self.assertNotEqual(specdigest.digest(s, {"a": 1}), specdigest.digest(s, {"a": 2}))

    def test_a_boolean_does_not_hash_like_the_number_one(self):
        s = self.spec()
        self.assertNotEqual(specdigest.digest(s, {"flag": True}),
                            specdigest.digest(s, {"flag": 1}))

    def test_unicode_is_hashed_stably(self):
        s = self.spec(acceptance={"name": "تحقق"})
        self.assertEqual(specdigest.digest(s, {"نص": "قيمة"}),
                         specdigest.digest(s, {"نص": "قيمة"}))

    def test_whitespace_in_the_encoding_does_not_matter(self):
        s = self.spec()
        self.assertNotIn(b" ", specdigest.canonical_bytes(s, {"a": 1, "b": [1, 2]}))

    def test_nan_and_infinity_are_refused(self):
        s = self.spec()
        for bad in (float("nan"), float("inf"), float("-inf")):
            with self.assertRaises(ValueError):
                specdigest.digest(s, {"n": bad})

    def test_matches_needs_a_recorded_digest(self):
        s = self.spec()
        d = specdigest.digest(s, s.payload)
        self.assertTrue(specdigest.matches(d, s, s.payload))
        self.assertFalse(specdigest.matches(None, s, s.payload))
        self.assertFalse(specdigest.matches("", s, s.payload))


class TestStoreMigration(unittest.TestCase):
    def test_an_old_database_gains_the_spec_digest_column(self):
        d = tempfile.mkdtemp(prefix="orch-mig-")
        try:
            path = os.path.join(d, "old.db")
            # the schema as it was before spec_digest existed
            raw = sqlite3.connect(path)
            raw.executescript(store_mod.SCHEMA.replace("  spec_digest TEXT,\n", ""))
            raw.commit()
            raw.close()
            st = OrchestrationStore(path, clock=lambda: 0.0)
            try:
                cols = {r[1] for r in st.db.execute("PRAGMA table_info(orch_tasks)")}
                self.assertIn("spec_digest", cols)
            finally:
                st.close()
        finally:
            shutil.rmtree(d, ignore_errors=True)


class TestDigestInLifecycle(Base):
    def setUp(self):
        Base.setUp(self)
        self.make()

    def digest_events(self, task_id, stage=None):
        out = []
        for e in self.events(task_id, type_="spec_digest_mismatch"):
            detail = e["detail"]
            if isinstance(detail, str):
                detail = json.loads(detail)
            if stage is None or detail.get("stage") == stage:
                out.append(detail)
        return out

    def test_submit_records_the_digest_of_the_approved_spec(self):
        t = self.submit({"n": 1}, acceptance={"name": "none"})
        meta = self.orch.store.get_task(t.task_id)
        self.assertTrue(meta["spec_digest"], "the approved digest must be recorded")
        self.assertEqual(len(meta["spec_digest"]), 64)

    def test_a_changed_spec_is_not_dispatched(self):
        r = self.scripted()
        t = self.submit({"n": 1})
        # edit a governing field behind the orchestrator's back
        self.orch.store.update_task(t.task_id, acceptance=json.dumps({"name": "other"}))
        self.orch.tick()
        self.assertEqual(r.started, [], "a spec edited after approval must not run")
        self.assertTrue(self.digest_events(t.task_id, stage="dispatch"))
        self.assertEqual(self.status_of(t.task_id), "queued")
        meta = self.orch.store.get_task(t.task_id)
        self.assertEqual(meta["last_failure_kind"], "spec_digest_mismatch")
        self.assertGreater(meta["backoff_until"], self.clk())

    def test_a_result_that_names_another_spec_version_is_rejected(self):
        r = self.scripted(caps=["x"])
        t = self.submit({"n": 1}, requires=["x"])
        self.orch.tick()
        ctx = self.attempt(r)
        ctx.set_outcome(models.RunOutcome("succeeded", result={"ok": 1},
                                          evidence={"spec_digest": "0" * 64}))
        self.orch.tick()
        self.assertNotEqual(self.status_of(t.task_id), "completed")
        self.assertTrue(self.digest_events(t.task_id, stage="result"))

    def test_a_result_that_does_not_name_its_spec_is_recorded_but_not_failed(self):
        """Deliberate: a worker that says nothing about its spec version is not
        treated as a mismatch. Failing it would break every worker that writes a
        result without echoing the digest; the event keeps the gap visible."""
        r = self.scripted(caps=["x"])
        t = self.submit({"n": 1}, requires=["x"])
        self.orch.tick()
        ctx = self.attempt(r)
        ctx.set_outcome(models.RunOutcome("succeeded", result={"ok": 1}, evidence={}))
        self.orch.tick()
        self.assertEqual(self.status_of(t.task_id), "completed")

    def test_verification_refuses_a_spec_that_changed_while_the_worker_ran(self):
        r = self.scripted(caps=["x"])
        t = self.submit({"n": 1}, requires=["x"])
        self.orch.tick()
        ctx = self.attempt(r)
        recorded = self.orch.store.get_task(t.task_id)["spec_digest"]
        self.orch.store.update_task(t.task_id, acceptance=json.dumps({"name": "other"}))
        ctx.set_outcome(models.RunOutcome("succeeded", result={"ok": 1},
                                          evidence={"spec_digest": recorded}))
        self.orch.tick()
        self.assertNotEqual(self.status_of(t.task_id), "completed")
        self.assertTrue(self.digest_events(t.task_id, stage="verification"))

    def test_an_unchanged_spec_still_completes(self):
        r = self.scripted(caps=["x"])
        t = self.submit({"n": 1}, requires=["x"])
        self.orch.tick()
        ctx = self.attempt(r)
        ctx.set_outcome(models.RunOutcome(
            "succeeded", result={"ok": 1},
            evidence={"spec_digest": self.orch.store.get_task(t.task_id)["spec_digest"]}))
        self.orch.tick()
        self.assertEqual(self.status_of(t.task_id), "completed")
        self.assertEqual(self.digest_events(t.task_id), [])


class TestCompatibilityWindow(Base):
    """Tasks submitted before spec identity existed: their digest is fixed at first
    dispatch and a missing echo is tolerated only inside the window."""

    def setUp(self):
        Base.setUp(self)
        self.make(max_inflight=2)

    def backfill_events(self, task_id):
        return self.events(task_id, type_="spec_digest_backfilled")

    def test_the_backfill_happens_once_and_never_overwrites(self):
        r = self.scripted(caps=["x"])
        t = self.submit({"n": 1}, requires=["x"])
        # a task that reached the store without a recorded digest, the way an
        # adopted orphan or a task from before spec identity did
        self.orch.store.update_task(t.task_id, spec_digest=None)
        self.orch.tick()
        self.assertEqual(len(self.backfill_events(t.task_id)), 1)
        recorded = self.orch.store.get_task(t.task_id)["spec_digest"]
        # a second call must keep the first record, even if the spec now differs
        spec = self.orch._spec_for(t.task_id)
        spec.acceptance = {"name": "changed"}
        self.assertEqual(self.orch._record_spec_digest(spec), recorded)
        self.assertEqual(self.orch.store.get_task(t.task_id)["spec_digest"], recorded)

    def test_meta_is_not_passed_to_the_worker(self):
        r = self.scripted(caps=["x"])
        t = self.submit({"n": 1}, requires=["x"], meta={"secret_setting": "not-for-workers"})
        self.orch.tick()
        ctx = self.attempt(r)
        blob = json.dumps({"payload": ctx.payload, "digest": ctx.spec_digest,
                           "priority": ctx.spec.priority})
        self.assertNotIn("secret_setting", blob)
        self.assertNotIn("not-for-workers", blob)

    def test_a_result_without_an_echo_is_refused_after_the_window(self):
        r = self.scripted(caps=["x"])
        t = self.submit({"n": 1}, requires=["x"])
        self.clk.t = specdigest.COMPAT_UNTIL.timestamp() + 1.0
        self.orch.tick()
        ctx = self.attempt(r)
        ctx.set_outcome(models.RunOutcome("succeeded", result={"ok": 1}, evidence={}))
        self.orch.tick()
        self.assertNotEqual(self.status_of(t.task_id), "completed")
        self.assertEqual(self.orch.store.get_task(t.task_id)["last_failure_kind"],
                         "spec_digest_mismatch")

    def test_a_result_without_an_echo_passes_inside_the_window(self):
        r = self.scripted(caps=["x"])
        t = self.submit({"n": 1}, requires=["x"])
        self.orch.tick()
        ctx = self.attempt(r)
        ctx.set_outcome(models.RunOutcome("succeeded", result={"ok": 1}, evidence={}))
        self.orch.tick()
        self.assertEqual(self.status_of(t.task_id), "completed")
        self.assertTrue(self.events(t.task_id, type_="spec_digest_missing_compat"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
