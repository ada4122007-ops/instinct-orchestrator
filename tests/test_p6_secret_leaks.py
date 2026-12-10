"""P6: a secret in a worker's failure text or traceback never reaches the store.

A worker that dies with a traceback, a provider error, or a verifier's evidence can all
carry a value the operator declared secret. The service already scrubbed the task file,
the rejection reason and the status heartbeat; the durable attempt record (the failure
error and the evidence, which holds the worker's stderr tail) was the path still open.
These tests pin the fix and the no-op default.
"""
import json
import os
import sqlite3
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from orchestrator import models, redact  # noqa: E402
from orchestrator.orchestrator import (WITHHELD_REDACTION_FAILED,  # noqa: E402
                                      Orchestrator)
from orchestrator.service import Service  # noqa: E402
from tests.test_orch_lifecycle import LifecycleBase  # noqa: E402

SECRET = "sk-live-9f2b7c41d8e5"
OTHER = "master-key-4d7a11c0"
TRACEBACK = ("Traceback (most recent call last):\n"
             '  File "worker.py", line 12, in <module>\n'
             "    client = make_client(%r)\n"
             "KeyError: 'GEMINI_API_KEY'")


def scrubber(*values):
    """The same shape the service supplies: one callable for strings and JSON values."""
    secrets = list(values)

    def scrub(value):
        if isinstance(value, str):
            return redact.text(value, secrets)
        if isinstance(value, (dict, list, tuple)):
            return redact.walk(value, secrets)
        return value
    return scrub


def raw_state(path):
    """Every byte SQLite has written, so a leak cannot hide in a column we forgot."""
    out = b""
    for name in (path, path + "-wal", path + "-shm"):
        if os.path.exists(name):
            with open(name, "rb") as f:
                out += f.read()
    return out


class TestRedactionUnit(unittest.TestCase):
    def test_a_traceback_string_is_scrubbed(self):
        text = TRACEBACK % SECRET
        self.assertIn(SECRET, text)
        self.assertNotIn(SECRET, redact.text(text, [SECRET]))
        self.assertIn(redact.MASK, redact.text(text, [SECRET]))

    def test_walk_reaches_nested_values_and_keys(self):
        value = {"stderr_tail": TRACEBACK % SECRET, SECRET: [{"deep": SECRET}]}
        out = redact.walk(value, [SECRET])
        self.assertNotIn(SECRET, json.dumps(out))

    def test_a_lookalike_is_not_mangled(self):
        near = SECRET[:-1] + "f"
        self.assertEqual(redact.text(near, [SECRET]), near)

    def test_a_short_value_is_not_treated_as_a_secret(self):
        self.assertEqual(redact.collect({"K": "abc"}, ["K"]), [])       # below MIN_SECRET_LEN
        self.assertEqual(redact.collect({"K": SECRET}, ["K"]), [SECRET])


class TestServiceScrubber(unittest.TestCase):
    def make(self, secrets):
        class Fake:
            pass
        fake = Fake()
        fake.secrets = list(secrets)
        fake._scrub_value = Service._scrub_value.__get__(fake, Fake)
        return fake

    def test_strings_and_json_values_both_go_through(self):
        fake = self.make([SECRET])
        self.assertNotIn(SECRET, fake._scrub_value("boom: %s" % SECRET))
        self.assertNotIn(SECRET, json.dumps(fake._scrub_value({"a": [SECRET]})))

    def test_a_non_string_passes_through_untouched(self):
        fake = self.make([SECRET])
        self.assertEqual(fake._scrub_value(7), 7)
        self.assertIsNone(fake._scrub_value(None))


class TestStoredEvidence(LifecycleBase):
    """The base builds and starts an orchestrator in setUp; `scrub` is chosen per class."""

    scrub_factory = None

    def make(self, **kw):
        if self.scrub_factory is not None:
            kw.setdefault("scrub", self.scrub_factory)
        return super().make(**kw)

    def dispatch(self, runner, payload=None, wid="w1", **kw):
        t = self.submit({} if payload is None else payload, **kw)
        self.o.tick()
        self.assertTrue(runner.started, "task was not dispatched")
        return t.task_id, runner.started[-1]

    def crash(self, ctx, error, evidence):
        ctx.set_outcome(models.RunOutcome("failed", error=error, kind="worker_crash",
                                          evidence=evidence))

    def test_a_traceback_in_the_evidence_is_scrubbed_in_the_store(self):
        self.scrub_factory = scrubber(SECRET, OTHER)
        self.setUp()
        r = self.scripted(caps=["x"])
        tid, ctx = self.dispatch(r, requires=["x"], max_attempts=1)
        self.crash(ctx, "worker exited 1: %s" % SECRET,
                   {"exit_code": 1, "stderr_tail": TRACEBACK % SECRET,
                    "env": {"KEY": SECRET, "MASTER": OTHER}})
        self.o.tick()
        self.assertEqual(self.status_of(tid), "failed")
        blob = raw_state(self.db)
        self.assertNotIn(SECRET.encode(), blob)
        self.assertNotIn(OTHER.encode(), blob)
        events = json.dumps(self.events(task_id=tid), default=str)
        self.assertNotIn(SECRET, events)
        self.assertIn(redact.MASK, events)          # the record still says something was there
        self.assertHealthy()

    def test_without_a_scrubber_the_hook_is_a_no_op(self):
        self.setUp()
        r = self.scripted(caps=["x"])
        tid, ctx = self.dispatch(r, requires=["x"], max_attempts=1)
        self.crash(ctx, "boom", {"stderr_tail": TRACEBACK % SECRET})
        self.o.tick()
        self.assertEqual(self.status_of(tid), "failed")
        self.assertIn(SECRET.encode(), raw_state(self.db))   # unchanged behaviour, opt-in

    def test_a_scrubber_that_raises_does_not_turn_the_failure_into_an_internal_error(self):
        def broken(value):
            raise RuntimeError("scrubber is broken")
        self.scrub_factory = broken
        self.setUp()
        r = self.scripted(caps=["x"])
        tid, ctx = self.dispatch(r, requires=["x"], max_attempts=1)
        self.crash(ctx, "worker crashed", {"stderr_tail": TRACEBACK % SECRET})
        self.o.tick()
        self.assertEqual(self.status_of(tid), "failed")
        kinds = [e["type"] for e in self.events(task_id=tid)]
        self.assertIn("failed_terminal", kinds)
        self.assertNotIn("internal_error", kinds)
        self.assertHealthy()

    def test_a_scrubber_that_raises_withholds_the_content_instead_of_storing_it_raw(self):
        # The task must carry on, but the content that could not be scrubbed must not be
        # stored: continuing to record raw text after a failed scrub writes the very
        # secret the scrubber exists to remove.
        def broken(value):
            raise RuntimeError("scrubber is broken: %s" % SECRET)
        self.scrub_factory = broken
        self.setUp()
        r = self.scripted(caps=["x"])
        tid, ctx = self.dispatch(r, requires=["x"], max_attempts=1)
        self.crash(ctx, "worker crashed", {"stderr_tail": TRACEBACK % SECRET})
        self.o.tick()
        self.assertEqual(self.status_of(tid), "failed")
        self.assertNotIn(SECRET.encode(), raw_state(self.db))     # not even in the WAL
        rec = json.dumps(self.events(task_id=tid), default=str)
        self.assertIn(WITHHELD_REDACTION_FAILED, rec)
        self.assertGreaterEqual(self.o.redact_failures, 1)

    def test_one_unscrubbable_value_does_not_cost_the_whole_record(self):
        def picky(value):
            # A real scrubber walks containers; this one refuses the one value it cannot
            # handle, which is what the orchestrator's per-leaf fallback exists for.
            if isinstance(value, str):
                if SECRET in value:
                    raise RuntimeError("cannot scrub this one")
                return value
            if isinstance(value, dict):
                return {k: picky(v) for k, v in value.items()}
            if isinstance(value, (list, tuple)):
                return [picky(v) for v in value]
            return value
        self.scrub_factory = picky
        self.setUp()
        r = self.scripted(caps=["x"])
        tid, ctx = self.dispatch(r, requires=["x"], max_attempts=1)
        self.crash(ctx, "worker crashed: %s" % SECRET, {"stderr_tail": "plain tail"})
        self.o.tick()
        self.assertEqual(self.status_of(tid), "failed")
        self.assertNotIn(SECRET.encode(), raw_state(self.db))
        rec = json.dumps(self.events(task_id=tid), default=str)
        self.assertIn("plain tail", rec)                 # the safe part survived
        self.assertIn(WITHHELD_REDACTION_FAILED, rec)    # the unsafe part did not

    def test_the_failed_scrubbers_own_message_never_reaches_the_store(self):
        # The exception a broken scrubber raises can quote the very value it failed on, so
        # the failure must be recorded as a fixed marker, never as the exception's text.
        def broken(value):
            raise RuntimeError("cannot redact %s" % SECRET)
        self.scrub_factory = broken
        self.setUp()
        r = self.scripted(caps=["x"])
        tid, ctx = self.dispatch(r, requires=["x"], max_attempts=1)
        self.crash(ctx, "worker crashed: %s" % SECRET, {"stderr_tail": TRACEBACK % SECRET})
        self.o.tick()
        self.assertEqual(self.status_of(tid), "failed")
        blob = raw_state(self.db)
        self.assertNotIn(SECRET.encode(), blob)
        self.assertNotIn(b"cannot redact", blob)          # not even the exception's own words
        events = json.dumps(self.events(task_id=tid), default=str)
        self.assertNotIn("cannot redact", events)
        self.assertIn(WITHHELD_REDACTION_FAILED, events)

    def test_a_secret_in_a_nested_key_or_deep_list_is_withheld_too(self):
        def broken(value):
            raise RuntimeError("scrubber is broken")
        self.scrub_factory = broken
        self.setUp()
        r = self.scripted(caps=["x"])
        tid, ctx = self.dispatch(r, requires=["x"], max_attempts=1)
        self.crash(ctx, "boom", {SECRET: [{"deep": [SECRET, {"deeper": SECRET}]}]})
        self.o.tick()
        self.assertEqual(self.status_of(tid), "failed")
        self.assertNotIn(SECRET.encode(), raw_state(self.db))
        self.assertGreaterEqual(self.o.redact_failures, 1)

    def test_every_write_path_that_can_carry_a_secret_is_scrubbed(self):
        # One run that touches the failure path, the completion path and the verification
        # events, then a check that no event anywhere in the store holds the secret.
        self.scrub_factory = scrubber(SECRET)
        self.setUp()
        r = self.scripted(caps=["x"])
        tid, ctx = self.dispatch(r, requires=["x"])
        r.finish(ctx, {"echo": "key %s" % SECRET, "nested": {"list": [SECRET]}})
        self.o.tick()
        events = json.dumps(self.events(task_id=tid), default=str)
        self.assertNotIn(SECRET, events)
        self.assertNotIn(SECRET.encode(), raw_state(self.db))

    def test_the_secret_is_absent_after_a_checkpoint_and_a_reopen(self):
        # Python-level assertions are not enough: the bytes have to be gone from the
        # database and the WAL, and stay gone once SQLite folds the WAL back in.
        self.scrub_factory = scrubber(SECRET)
        self.setUp()
        r = self.scripted(caps=["x"])
        tid, ctx = self.dispatch(r, requires=["x"], max_attempts=1)
        self.crash(ctx, "worker exited 1: %s" % SECRET, {"stderr_tail": TRACEBACK % SECRET})
        self.o.tick()
        self.assertNotIn(SECRET.encode(), raw_state(self.db))
        conn = sqlite3.connect(self.db)
        conn.execute("PRAGMA wal_checkpoint(FULL)")
        conn.close()
        self.assertNotIn(SECRET.encode(), raw_state(self.db))
        again = Orchestrator(self.db)
        try:
            again.start(recover=False)
            rows = again.store.events(task_id=tid)
            self.assertNotIn(SECRET, json.dumps(rows, default=str))
        finally:
            again.close()

    def test_a_successful_result_is_scrubbed_too(self):
        self.scrub_factory = scrubber(SECRET)
        self.setUp()
        r = self.scripted(caps=["x"])
        tid, ctx = self.dispatch(r, requires=["x"])
        r.finish(ctx, {"echo": "the key was %s" % SECRET})
        self.o.tick()
        self.assertEqual(self.status_of(tid), "completed")
        self.assertNotIn(SECRET.encode(), raw_state(self.db))
        self.assertHealthy()


if __name__ == "__main__":
    unittest.main()
