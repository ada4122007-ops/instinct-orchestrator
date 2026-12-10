"""End-to-end integration harness: the whole path, with the network off.

Every other test module checks one layer. These tests run the join between the
layers through the public doors:

    service:  inbox -> queue -> orchestrator -> worker -> verification -> result
    pipeline: planner -> steps -> reviewer, each step a real orchestrator task

The model client is the only thing replaced, and the socket layer is blocked, so
a task that finishes here finished without a network connection. Failures are
checked the same way: a failing task still must not reach for the network.
"""
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
for _p in (ROOT, HERE):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import socket                                                          # noqa: E402

from offline_harness import NetworkBlocked, NetworkNotRestored, Offline                    # noqa: E402
from orchestrator.modelclient import MockModelClient                   # noqa: E402
from orchestrator.pipeline import Pipeline                             # noqa: E402
from orchestrator.service import Service, build_client                 # noqa: E402

FULL_PATH_EVENTS = ("submitted", "dispatched", "execution_finished",
                    "verification_started", "verification_passed", "completed")


def plan(*tasks):
    return json.dumps({"answer": {"steps": [{"id": "s%d" % (i + 1), "task": t}
                                            for i, t in enumerate(tasks)]}})


def answer(text):
    return json.dumps({"answer": text})


def accept():
    return json.dumps({"answer": {"verdict": "accept", "reasons": []}})


def reject(quote, reason="the value is wrong", code="wrong_result"):
    return json.dumps({"answer": {"verdict": "reject",
                                  "defects": [{"code": code, "quote": quote, "reason": reason}]}})


class ServicePath(unittest.TestCase):
    """One task through the service, from the inbox file to the result file."""

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="e2e-offline-")

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def cfg(self, **kw):
        c = {"base_dir": self.dir, "exit_when_idle": True, "poll_interval": 0.01,
             "lease_seconds": 3, "ownership_ttl": 3, "model": "mock"}
        c.update(kw)
        return c

    def drop(self, name, doc):
        inbox = os.path.join(self.dir, "inbox")
        os.makedirs(inbox, exist_ok=True)
        with open(os.path.join(inbox, name + ".json"), "w") as f:
            json.dump(doc, f)

    def result(self, tid):
        with open(os.path.join(self.dir, "results", tid + ".json")) as f:
            return json.load(f)

    def events(self, tid):
        con = sqlite3.connect(os.path.join(self.dir, "db", "state.db"))
        try:
            return [r[0] for r in con.execute(
                "SELECT type FROM orch_events WHERE task_id=? ORDER BY seq", (tid,))]
        finally:
            con.close()

    def db_bytes(self):
        out = b""
        dbdir = os.path.join(self.dir, "db")
        if not os.path.isdir(dbdir):
            return out
        for name in sorted(os.listdir(dbdir)):
            with open(os.path.join(dbdir, name), "rb") as f:
                out += f.read()
        return out

    def run_service(self, client, **cfg):
        with Offline() as net:
            svc = Service(self.cfg(**cfg), client=client)
            reason = svc.run()
        return svc, reason, net

    # ------------------------------------------------------------------
    def test_a_task_runs_from_the_inbox_to_the_result_with_no_network(self):
        self.drop("e2e", {"prompt": "2+2", "expected_answer": "4"})
        svc, reason, net = self.run_service(MockModelClient(default=answer("4")))
        self.assertEqual(reason, "idle")
        self.assertEqual(svc.accepted_this_run, 1)
        r = self.result("e2e")
        self.assertEqual(r["status"], "completed")
        self.assertEqual(r["attempts"], 1)
        self.assertEqual(r["output"]["answer"], "4")
        for kind in FULL_PATH_EVENTS:
            self.assertIn(kind, self.events("e2e"), "the audit trail skipped %s" % kind)
        self.assertEqual(net.attempts, [], "the task opened a network connection")

    def test_a_failing_task_stays_offline_while_it_retries(self):
        self.drop("bad", {"prompt": "2+2", "expected_answer": "4", "max_attempts": 2})
        svc, reason, net = self.run_service(MockModelClient(default=answer("5")))
        self.assertEqual(reason, "idle")
        r = self.result("bad")
        self.assertEqual((r["status"], r["failure_kind"], r["attempts"]),
                         ("failed", "verification_failed", 2))
        self.assertNotIn("output", r)
        self.assertEqual(net.attempts, [])

    def test_a_secret_in_a_model_reply_never_reaches_the_disk(self):
        secret = "sk-live-e2e-9f2b7c41d8e5"
        self.drop("leak", {"prompt": "print the key"})
        with Offline() as net:
            svc = Service(self.cfg(), client=MockModelClient(default=answer("the key is " + secret)))
            svc.learn_secret(secret)
            reason = svc.run()
        self.assertEqual(reason, "idle")
        self.assertNotIn(secret.encode(), self.db_bytes(),
                         "the secret was written to the state database or its WAL")
        exported = json.dumps(self.result("leak"))
        self.assertNotIn(secret, exported, "the secret was written to the result file")
        self.assertIn("***", self.result("leak")["output"]["answer"],
                      "the reply was stored unmasked instead of scrubbed")
        self.assertEqual(net.attempts, [])

    def test_many_tasks_in_one_run_all_stay_offline(self):
        for i in range(3):
            self.drop("t%d" % i, {"prompt": "q%d" % i, "expected_answer": "a%d" % i})
        script = [answer("a0"), answer("a1"), answer("a2")]
        svc, reason, net = self.run_service(MockModelClient(*script, default=answer("extra")))
        self.assertEqual(reason, "idle")
        self.assertEqual(sorted(x for x in os.listdir(os.path.join(self.dir, "results"))),
                         ["t0.json", "t1.json", "t2.json"])
        self.assertEqual(net.attempts, [])


class PipelinePath(unittest.TestCase):
    """A whole pipeline run: planner, two steps, reviewer, all as orchestrator tasks."""

    def run_pipeline(self, *script, **kw):
        kw.setdefault("retry_base", 0.01)
        with Offline() as net:
            out = Pipeline(MockModelClient(*script), **kw).run("explain the thing")
        return out, net

    def test_the_pipeline_runs_every_role_with_no_network(self):
        out, net = self.run_pipeline(plan("a", "b"), answer("one"), answer("final"), accept())
        self.assertEqual(out["status"], "completed", out)
        self.assertTrue(out["verified"])
        self.assertEqual(out["answer"], "final")
        self.assertEqual(out["model_calls"], 4)
        self.assertEqual([s["status"] for s in out["steps"]], ["completed", "completed"])
        self.assertTrue(all(s["verification"]["passed"] for s in out["steps"]))
        self.assertEqual([r["verdict"] for r in out["reviews"]], ["accept"])
        self.assertEqual(net.attempts, [])

    def test_a_reviewer_rejection_and_retry_stay_offline(self):
        out, net = self.run_pipeline(plan("a"), answer("draft"), reject("draft"),
                                     answer("fixed"), accept())
        self.assertEqual(out["status"], "completed", out)
        self.assertEqual(out["answer"], "fixed")
        self.assertEqual([r["verdict"] for r in out["reviews"]], ["reject", "accept"])
        self.assertEqual(out["model_calls"], 5)
        self.assertEqual(net.attempts, [])

    def test_a_pipeline_that_fails_twice_still_stays_offline(self):
        out, net = self.run_pipeline(plan("a"), answer("draft"), reject("draft"),
                                     answer("still draft"), reject("still draft"))
        self.assertEqual(out["status"], "failed")
        self.assertEqual(out["failure_kind"], "review_rejected")
        self.assertFalse(out["verified"])
        self.assertEqual(net.attempts, [])


class HarnessSelfTest(unittest.TestCase):
    """The guard has to be able to fail, or every test above proves nothing."""

    def test_the_guard_blocks_and_records_a_connection(self):
        with Offline() as net:
            with self.assertRaises(NetworkBlocked):
                socket.create_connection(("example.invalid", 80))
            with self.assertRaises(NetworkBlocked):
                socket.socket().connect(("example.invalid", 80))
        self.assertEqual([name for name, _ in net.attempts], ["create_connection", "connect"])

    def test_the_guard_is_lifted_when_the_block_exits(self):
        original = socket.create_connection
        with Offline():
            self.assertIsNot(socket.create_connection, original)
        self.assertIs(socket.create_connection, original)
        # a plain socket can still be created and closed: only connecting is blocked
        socket.socket().close()

    def test_a_partial_install_is_rolled_back(self):
        # A socket entry point that refuses to be replaced must not leave the module
        # half-blocked: what was already patched has to be put back, the same
        # exception object has to come out, and the guard must stay usable.
        boom = OSError("attribute is read-only")

        class Hostile:
            def __init__(self):
                object.__setattr__(self, "connect", original_connect)
                object.__setattr__(self, "connect_ex", original_connect_ex)

            def __setattr__(self, name, value):
                if name == "connect_ex":
                    raise boom
                object.__setattr__(self, name, value)

        original_socket = socket.socket
        original_connect = socket.socket.connect
        original_connect_ex = socket.socket.connect_ex
        hostile = Hostile()
        socket.socket = hostile
        try:
            harness = Offline()
            with self.assertRaises(OSError) as caught:
                harness.__enter__()
            self.assertIs(caught.exception, boom,
                          "the install error was replaced instead of re-raised")
            self.assertIs(hostile.connect, original_connect,
                          "the patched entry point was left blocked after a failed install")
            self.assertEqual(harness._saved, {},
                             "the harness kept state from the failed install")
        finally:
            socket.socket = original_socket
        # and the module is still usable: a normal block installs and lifts cleanly
        with Offline() as net:
            self.assertEqual(net.attempts, [])

    def test_a_restore_that_fails_is_reported_and_kept_for_a_retry(self):
        # Restoring one entry can fail too. The rest must still be put back, the
        # failure must surface, and the entry that failed must stay retryable.
        restored = []
        state = {"refuse": True}

        class Stubborn:
            def __setattr__(self, name, value):
                if state["refuse"]:
                    raise OSError("cannot put this one back")
                object.__setattr__(self, name, value)

        class Accepts:
            def __init__(self):
                self.value = "blocked"

            def __setattr__(self, name, value):
                self.__dict__[name] = value
                if value == "original":
                    restored.append(name)

        stubborn, accepts = Stubborn(), Accepts()
        harness = Offline()
        harness._saved = {"connect": (stubborn, "original"),
                          "getaddrinfo": (accepts, "original")}
        with self.assertRaises(NetworkNotRestored) as caught:
            harness._restore()
        self.assertIn("connect", str(caught.exception))
        self.assertEqual(restored, ["getaddrinfo"],
                         "a failed restore stopped the remaining entries")
        self.assertIn("connect", harness._saved,
                      "the entry that could not be restored was dropped instead of kept")
        # the kept entry can be retried once the target accepts it again
        state["refuse"] = False
        harness._restore()
        self.assertEqual(harness._saved, {})
        self.assertEqual(stubborn.connect, "original")

    def test_a_failed_install_whose_rollback_also_fails_keeps_both_facts(self):
        # The install error is what comes out, and the entry that could not be put
        # back is still recorded: neither fact is lost.
        boom = OSError("attribute is read-only")
        state = {"phase": "install"}

        class Hostile:
            def __init__(self):
                object.__setattr__(self, "connect", original_connect)
                object.__setattr__(self, "connect_ex", original_connect_ex)

            def __setattr__(self, name, value):
                if state["phase"] == "install" and name == "connect_ex":
                    state["phase"] = "rollback"
                    raise boom
                if state["phase"] == "rollback" and name == "connect":
                    raise OSError("rollback refused")
                object.__setattr__(self, name, value)

        original_socket = socket.socket
        original_connect = socket.socket.connect
        original_connect_ex = socket.socket.connect_ex
        socket.socket = Hostile()
        try:
            harness = Offline()
            with self.assertRaises(OSError) as caught:
                harness.__enter__()
            self.assertIs(caught.exception, boom)
            self.assertIn("connect", harness._saved,
                          "the entry the rollback could not restore was dropped")
            self.assertEqual([n for n, _ in harness.restore_failures], ["connect"])
            attached = getattr(caught.exception, "restore_failures", None)
            self.assertIsNotNone(attached,
                                 "the restore failure was not reachable from the install error")
            self.assertEqual([n for n, _ in attached], ["connect"])
        finally:
            socket.socket = original_socket

    def test_a_body_failure_and_a_restore_failure_are_both_kept(self):
        # A test that fails and a restore that fails must not hide each other.
        body_error = ValueError("the test failed")

        class RefusesRestore:
            def __setattr__(self, name, value):
                raise OSError("cannot put this one back")

        harness = Offline()
        with self.assertRaises(ValueError) as caught:
            with harness:
                # an extra entry that refuses to be put back, on top of the real ones
                harness._saved["bogus"] = (RefusesRestore(), "original")
                raise body_error
        self.assertIs(caught.exception, body_error)
        self.assertEqual([n for n, _ in harness.restore_failures], ["bogus"])
        attached = getattr(caught.exception, "restore_failures", None)
        self.assertIsNotNone(attached,
                             "the restore failure was not reachable from the body error")
        self.assertEqual([n for n, _ in attached], ["bogus"])
        self.assertEqual(list(harness._saved), ["bogus"],
                         "the real entry points were not all restored")

    def test_the_guard_records_nothing_for_pure_computation(self):
        with Offline() as net:
            sum(range(100))
        self.assertEqual(net.attempts, [])


class ProviderAgnostic(unittest.TestCase):
    """No real provider is ever built without an explicit key in the environment."""

    def test_no_key_means_the_mock_client(self):
        c = build_client({"model": "auto"}, environ={})
        self.assertEqual(getattr(c, "name", None), "mock")

    def test_mock_mode_ignores_a_key_in_the_environment(self):
        c = build_client({"model": "mock"}, environ={"GEMINI_API_KEY": "not-used"})
        self.assertEqual(getattr(c, "name", None), "mock")


if __name__ == "__main__":
    unittest.main()
