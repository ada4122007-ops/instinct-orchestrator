"""The spec digest is the only record of what was approved, so nothing else may move it.

Four holes closed here, all found in review of the spec-identity work:

1. `update_task` could write `spec_digest` and `spec_status` directly, which made the
   pin advisory: any caller holding the store could relabel a task as approved under a
   digest of its choosing. Those two columns now leave the store only through
   `pin_spec_digest`, whose conditional UPDATE is what makes a pin happen once.
2. The canonical form coerced dict keys with `str()` and fell back to `default=str`,
   so a spec the store could not reproduce still hashed to something. A digest that
   does not survive a save and reload identifies nothing. Both coercions are refused.
3. A governing field could be edited while a worker ran or a result was verified, which
   changed the terms under an assignment that had already been dispatched. The store
   now refuses those edits while a spec is pinned or an assignment is live.
4. The worker's echo of the digest is a claim, not proof, but a missing or different
   claim must never be approved as if it matched. The negative cases are pinned here,
   including the one deliberate exception: a task created before the cutover, inside
   the compatibility window, may finish without an echo.
"""
import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import orch_support  # noqa: E402,F401
from orch_support import Base, Clock  # noqa: E402

from orchestrator import models, specdigest  # noqa: E402
from orchestrator.store import OrchestrationStore, StoreError  # noqa: E402


def _raw_task_update(store, task_id, **fields):
    """Write orch_tasks columns behind the storage interface.

    Only for building states the interface deliberately refuses: an unpinned task
    (how a task from before spec identity looks) and out-of-band tampering, which is
    exactly what the digest check exists to catch.
    """
    q = ", ".join("%s=?" % k for k in fields)
    with store.tx():
        store._exec("UPDATE orch_tasks SET %s WHERE task_id=?" % q,
                    (*fields.values(), task_id))


class TestDigestFieldsAreNotEditable(Base):
    def setUp(self):
        Base.setUp(self)
        self.make(max_inflight=2)

    def test_the_store_refuses_to_write_the_digest_fields(self):
        t = self.submit({"n": 1})
        for field in ("spec_digest", "spec_status"):
            with self.assertRaises(StoreError) as caught:
                self.orch.store.update_task(t.task_id, **{field: "deadbeef"})
            self.assertIn(field, str(caught.exception))

    def test_the_digest_fields_are_refused_after_a_pin_too(self):
        t = self.submit({"n": 1})
        recorded = self.orch.store.get_task(t.task_id)["spec_digest"]
        self.assertTrue(recorded)
        with self.assertRaises(StoreError):
            self.orch.store.update_task(t.task_id, spec_digest="0" * 64)
        self.assertEqual(self.orch.store.get_task(t.task_id)["spec_digest"], recorded)

    def test_a_second_pin_keeps_the_first_digest(self):
        t = self.submit({"n": 1})
        recorded = self.orch.store.get_task(t.task_id)["spec_digest"]
        again, won = self.orch.store.pin_spec_digest(
            t.task_id, "b" * 64, specdigest.STATUS_PINNED)
        self.assertFalse(won, "a pinned task must not accept a second pin")
        self.assertEqual(again, recorded)
        self.assertEqual(self.orch.store.get_task(t.task_id)["spec_digest"], recorded)

    def test_a_governing_field_is_refused_once_the_spec_is_pinned(self):
        t = self.submit({"n": 1})
        with self.assertRaises(StoreError) as caught:
            self.orch.store.update_task(t.task_id, acceptance=json.dumps({"name": "other"}))
        self.assertIn("acceptance", str(caught.exception))
        self.assertNotEqual(self.orch.store.get_task(t.task_id)["acceptance"],
                            json.dumps({"name": "other"}))

    def test_a_governing_field_is_refused_while_an_assignment_is_live(self):
        r = self.scripted(caps=["x"])
        t = self.submit({"n": 1}, requires=["x"])
        self.orch.tick()
        self.attempt(r)
        # the pin is the first line of defence; remove it to reach the second
        _raw_task_update(self.orch.store, t.task_id, spec_digest=None, spec_status=None)
        with self.assertRaises(StoreError) as caught:
            self.orch.store.update_task(t.task_id, requires=json.dumps(["x", "y"]))
        self.assertIn("live", str(caught.exception))

    def test_max_attempts_has_no_write_path_through_the_store(self):
        """specdigest.GOVERNING lists max_attempts. It is not a column of this table:
        it lives on the core task row and is written once, at enqueue."""
        t = self.submit({"n": 1})
        with self.assertRaises(StoreError) as caught:
            self.orch.store.update_task(t.task_id, max_attempts=9)
        self.assertIn("max_attempts", str(caught.exception))

    def test_a_changed_max_attempts_is_caught_at_dispatch(self):
        """The digest covers max_attempts, so an out-of-band change on the core row
        stops the task at dispatch instead of running it under new terms."""
        r = self.scripted(caps=["x"])
        t = self.submit({"n": 1}, requires=["x"])
        with self.orch.store.tx():
            self.orch.store._exec("UPDATE tasks SET max_attempts=9 WHERE id=?", (t.task_id,))
        self.orch.tick()
        self.assertEqual(r.started, [], "a task whose max_attempts changed must not run")
        self.assertEqual(self.orch.store.get_task(t.task_id)["last_failure_kind"],
                         "spec_digest_mismatch")

    def test_the_payload_cannot_be_edited_through_the_store(self):
        """The payload is hashed with the spec. It is written once, when the task is
        enqueued, and the orchestrator's store refuses the field outright."""
        t = self.submit({"n": 1})
        with self.assertRaises(StoreError) as caught:
            self.orch.store.update_task(t.task_id, payload={"n": 2})
        self.assertIn("payload", str(caught.exception))
        self.assertEqual(self.orch._spec_for(t.task_id).payload, {"n": 1})

    def test_a_pin_and_an_edit_never_leave_a_digest_vouching_for_new_terms(self):
        """The guard sits inside the write, not in a read before it.

        A task with no digest yet is the window: one thread pins it while another
        edits a governing field. Either the edit is refused, or it landed first and
        the digest that gets pinned no longer describes the spec, which is exactly
        what the dispatch and verification checks refuse. What must never happen is
        a task whose digest vouches for terms it no longer has.
        """
        import threading
        t = self.submit({"n": 1})
        _raw_task_update(self.orch.store, t.task_id, spec_digest=None, spec_status=None)
        spec = self.orch._spec_for(t.task_id)
        original = specdigest.digest(spec, spec.payload)
        barrier = threading.Barrier(2)
        outcome = {}

        def pin():
            barrier.wait()
            outcome["pin"] = self.orch.store.pin_spec_digest(
                t.task_id, original, specdigest.STATUS_PINNED)

        def edit():
            barrier.wait()
            try:
                self.orch.store.update_task(t.task_id, acceptance=json.dumps({"name": "other"}))
                outcome["edit"] = "written"
            except StoreError:
                outcome["edit"] = "refused"

        threads = [threading.Thread(target=pin), threading.Thread(target=edit)]
        for th in threads:
            th.start()
        for th in threads:
            th.join(10)
        self.assertEqual(sorted(outcome), ["edit", "pin"])
        if outcome["edit"] == "written":
            now = self.orch._spec_for(t.task_id)
            self.assertNotEqual(specdigest.digest(now, now.payload),
                                self.orch.store.get_task(t.task_id)["spec_digest"],
                                "the pinned digest still vouches for edited terms")

    def test_a_scheduling_field_is_still_editable(self):
        t = self.submit({"n": 1})
        self.orch.store.update_task(t.task_id, priority=9)
        self.assertEqual(self.orch.store.get_task(t.task_id)["priority"], 9)


class TestCanonicalStrictness(unittest.TestCase):
    def spec(self, **kw):
        return models.TaskSpec({}, **kw)

    def test_a_non_string_key_is_refused(self):
        with self.assertRaises(ValueError):
            specdigest.digest(self.spec(), {"m": {1: "one"}})

    def test_a_boolean_key_is_refused_instead_of_becoming_true(self):
        # str(True) is "True" while JSON writes "true": the two representations
        # cannot both name the same spec, so neither is allowed to stand in.
        with self.assertRaises(ValueError):
            specdigest.digest(self.spec(), {"m": {True: 1}})

    def test_a_none_key_is_refused(self):
        with self.assertRaises(ValueError):
            specdigest.digest(self.spec(acceptance={None: "x"}), {})

    def test_an_unrepresentable_value_is_refused_not_coerced(self):
        with self.assertRaises(TypeError):
            specdigest.canonical_bytes(self.spec(), {"x": object()})

    def test_a_string_key_nested_deep_is_still_accepted(self):
        spec = self.spec()
        self.assertEqual(specdigest.digest(spec, {"a": {"b": {"c": [1, True, None]}}}),
                         specdigest.digest(spec, {"a": {"b": {"c": [1, True, None]}}}))


class TestDigestSurvivesTheStore(Base):
    def setUp(self):
        Base.setUp(self)
        self.make(max_inflight=2)

    def test_the_digest_of_a_reloaded_task_matches_the_recorded_one(self):
        t = self.submit({"n": 1, "flag": True, "none": None, "nested": {"a": [1, 2.5]}},
                        acceptance={"verifier": "accept", "flag": True, "none": None})
        recorded = self.orch.store.get_task(t.task_id)["spec_digest"]
        self.assertTrue(recorded)
        # read the spec back from disk through a fresh orchestrator on the same file
        self.orch.close()
        self.orch = self.make()
        spec = self.orch._spec_for(t.task_id)
        self.assertIs(spec.payload["flag"], True)
        self.assertIsNone(spec.payload["none"])
        self.assertEqual(specdigest.digest(spec, spec.payload), recorded)

    def test_the_boolean_and_the_number_do_not_collide_after_a_reload(self):
        t = self.submit({"n": True})
        recorded = self.orch.store.get_task(t.task_id)["spec_digest"]
        spec = models.TaskSpec({"n": 1})
        self.assertNotEqual(specdigest.digest(spec, spec.payload), recorded)


class TestNoEditDuringVerification(Base):
    def setUp(self):
        Base.setUp(self)
        self.make(max_inflight=2)

    def test_an_edit_attempted_during_verification_is_refused(self):
        r = self.scripted(caps=["x"])
        refused = []
        approved = []

        def probe(ctx):
            try:
                self.orch.store.update_task(
                    ctx.task_id, acceptance=json.dumps({"verifier": "accept", "name": "other"}))
            except StoreError as e:
                refused.append(str(e))
            approved.append(True)
            return True

        self.orch.verifier.register_callable("o4_probe", probe)
        t = self.submit({"n": 1}, requires=["x"],
                        acceptance={"verifier": "callable", "name": "o4_probe"})
        recorded = self.orch.store.get_task(t.task_id)["spec_digest"]
        self.orch.tick()
        ctx = self.attempt(r)
        ctx.set_outcome(models.RunOutcome("succeeded", result={"ok": 1},
                                          evidence={"spec_digest": recorded}))
        self.orch.tick()
        self.assertTrue(approved, "the verifier never ran")
        self.assertTrue(refused, "the edit was not refused")
        self.assertIn("acceptance", refused[0])
        # the result is approved under the spec that was approved, and only that one
        self.assertEqual(self.status_of(t.task_id), "completed")
        self.assertEqual(self.orch.store.get_task(t.task_id)["spec_digest"], recorded)


class TestTheEchoIsRequired(Base):
    def setUp(self):
        Base.setUp(self)
        # after the cutover, so no compatibility allowance applies
        self.clk = Clock(specdigest.CUTOVER.timestamp() + 3600)
        self.make(max_inflight=2)

    def test_a_new_task_that_does_not_name_its_spec_is_not_approved(self):
        r = self.scripted(caps=["x"])
        t = self.submit({"n": 1}, requires=["x"])
        self.orch.tick()
        ctx = self.attempt(r)
        ctx.set_outcome(models.RunOutcome("succeeded", result={"ok": 1}, evidence={}))
        self.orch.tick()
        self.assertNotEqual(self.status_of(t.task_id), "completed")
        self.assertEqual(self.orch.store.get_task(t.task_id)["last_failure_kind"],
                         "spec_digest_mismatch")

    def test_a_new_task_that_names_another_spec_is_not_approved(self):
        r = self.scripted(caps=["x"])
        t = self.submit({"n": 1}, requires=["x"])
        self.orch.tick()
        ctx = self.attempt(r)
        ctx.set_outcome(models.RunOutcome("succeeded", result={"ok": 1},
                                          evidence={"spec_digest": "0" * 64}))
        self.orch.tick()
        self.assertNotEqual(self.status_of(t.task_id), "completed")
        self.assertEqual(self.orch.store.get_task(t.task_id)["last_failure_kind"],
                         "spec_digest_mismatch")

    def test_a_failed_result_is_judged_on_its_own_kind(self):
        """A failed attempt is never approved, so its echo decides nothing: the
        failure keeps the worker's kind instead of turning into a spec mismatch."""
        r = self.scripted(caps=["x"])
        t = self.submit({"n": 1}, requires=["x"])
        self.orch.tick()
        ctx = self.attempt(r)
        ctx.set_outcome(models.RunOutcome("failed", kind="invalid_input", error="boom",
                                          evidence={"spec_digest": "0" * 64}))
        self.orch.tick()
        self.assertEqual(self.orch.store.get_task(t.task_id)["last_failure_kind"],
                         "invalid_input")
        self.assertFalse([e for e in self.events(t.task_id, type_="spec_digest_mismatch")])


class TestTheCompatibilityWindow(Base):
    def setUp(self):
        Base.setUp(self)
        self.make(max_inflight=2)

    def assignment(self, task_id):
        rows = self.orch.store.assignments_for(task_id)
        self.assertTrue(rows)
        return dict(rows[-1])

    def test_a_pre_cutover_task_may_finish_silently_only_inside_the_window(self):
        r = self.scripted(caps=["x"])
        t = self.submit({"n": 1}, requires=["x"])   # created at the clock's start: pre-cutover
        self.orch.tick()
        self.attempt(r)
        a = self.assignment(t.task_id)
        inside = specdigest.COMPAT_UNTIL.timestamp() - 1
        outside = specdigest.COMPAT_UNTIL.timestamp()
        self.assertTrue(self.orch._compat_allows_silence(a, inside))
        self.assertFalse(self.orch._compat_allows_silence(a, outside))
        # the allowance is recorded once, with the instant it ends
        compat = self.events(t.task_id, type_="spec_digest_missing_compat")
        self.assertEqual(len(compat), 1)
        self.assertTrue(self.orch._compat_allows_silence(a, inside))
        self.assertEqual(len(self.events(t.task_id, type_="spec_digest_missing_compat")), 1)

    def test_a_post_cutover_task_never_gets_the_allowance(self):
        r = self.scripted(caps=["x"])
        t = self.submit({"n": 1}, requires=["x"])
        self.orch.tick()
        self.attempt(r)
        _raw_task_update(self.orch.store, t.task_id,
                         created_at=specdigest.CUTOVER.timestamp() + 1)
        a = self.assignment(t.task_id)
        self.assertFalse(self.orch._compat_allows_silence(
            a, specdigest.CUTOVER.timestamp() + 2))


if __name__ == "__main__":
    unittest.main()
