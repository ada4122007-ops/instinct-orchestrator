"""A result is accepted once, and never from a worker whose identity was revoked.

Two things this file pins down:

  * revocation is checked when the result arrives, not only when the worker was
    registered. A worker revoked while its attempt is still running still holds a
    valid key, so the signature cannot settle the question - the registry has to be
    asked at acceptance time.
  * a revoked failure is terminal: retrying would hand the task back to the identity
    that was just revoked.
"""
import json
import os
import shutil
import sys
import tempfile
import textwrap
import threading
import time
import types
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
from orchestrator import models, policy, workerlib  # noqa: E402
from orchestrator.service import Service  # noqa: E402
from orchestrator.workers import ProcessRunner  # noqa: E402

MASTER = "master-secret-9d31be"
MASTER_ENV = "ORCH_TEST_AUTH_MASTER"

# Runs, then waits for a release file before finishing: this gives the test a window
# in which the worker is running and can be revoked before its result arrives.
SLOW = """
import os, sys, time
sys.path.insert(0, %r)
from orchestrator.workerlib import main
def work(payload, spec):
    with open(os.path.join(spec["dir"], "ran.marker"), "w") as f:
        f.write("ran")
    release = os.path.join(spec["dir"], "release")
    for _ in range(2000):
        if os.path.exists(release):
            break
        time.sleep(0.01)
    return {"answer": "late"}
if __name__ == "__main__":
    raise SystemExit(main(work, auth_key=os.environ.get("ORCH_WORKER_KEY")))
""" % ROOT

QUICK = """
import os, sys
sys.path.insert(0, %r)
from orchestrator.workerlib import main
def work(payload, spec):
    return {"answer": "ok"}
if __name__ == "__main__":
    raise SystemExit(main(work, auth_key=os.environ.get("ORCH_WORKER_KEY")))
""" % ROOT


class AcceptanceGateTests(unittest.TestCase):
    """The gate itself: asked for this worker's id, and terminal when it says revoked."""

    def _runner(self, seen, revoked):
        return ProcessRunner([sys.executable, "-c", "pass"], worker_id="cli-1",
                             auth_key="k" * 16,
                             is_revoked=lambda wid: seen.append(wid) or wid in revoked)

    def _ctx(self, d):
        return types.SimpleNamespace(
            stderr_path=os.path.join(d, "stderr.log"),
            result_path=os.path.join(d, "result.json"),
            task_id="t1", attempt=1)

    def test_the_gate_is_asked_for_the_worker_that_ran(self):
        d = tempfile.mkdtemp(prefix="orch-accept-")
        self.addCleanup(shutil.rmtree, d, True)
        seen = []
        runner = self._runner(seen, set())
        out = runner._read_result(self._ctx(d), 0)
        self.assertEqual(seen, ["cli-1"])
        self.assertEqual(out.kind, "worker_crash")  # no result file: the old path

    def test_a_revoked_worker_gets_no_result_accepted(self):
        d = tempfile.mkdtemp(prefix="orch-accept-")
        self.addCleanup(shutil.rmtree, d, True)
        ctx = self._ctx(d)
        # A perfectly signed result sitting there: the gate must refuse it anyway.
        doc = workerlib.sign({"ok": True, "result": {"answer": "forged"},
                              "task_id": "t1", "attempt": 1, "worker_id": "cli-1"},
                             "k" * 16)
        with open(ctx.result_path, "w") as f:
            json.dump(doc, f)
        out = self._runner([], {"cli-1"})._read_result(ctx, 0)
        self.assertEqual(out.status, "failed")
        self.assertEqual(out.kind, "revoked")
        self.assertIn("revoked", out.error)

    def test_a_revoked_failure_is_terminal(self):
        self.assertEqual(models.normalize_kind("revoked"), "revoked")
        self.assertIn("revoked", models.PERMANENT_KINDS)
        decision = policy.decide({}, {"attempts": 1, "max_attempts": 5}, "revoked")
        self.assertFalse(decision.retry)


class ServiceRevocationTests(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="orch-revoke-")
        os.environ[MASTER_ENV] = MASTER

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)
        os.environ.pop(MASTER_ENV, None)

    def _write(self, name, src):
        path = os.path.join(self.d, name)
        with open(path, "w") as f:
            f.write(textwrap.dedent(src))
        return path

    def cfg(self, command, **kw):
        c = {"base_dir": os.path.join(self.d, "run"), "exit_when_idle": True,
             "poll_interval": 0.01, "lease_seconds": 5, "ownership_ttl": 5,
             "attempt_timeout": 30, "max_attempts": 1, "auth_master_env": MASTER_ENV,
             "extra_workers": [{"id": "cli-1", "capabilities": ["cli"],
                                "command": [sys.executable, command],
                                "env_allow": [MASTER_ENV]}]}
        c.update(kw)
        return c

    def drop(self, tid, doc):
        inbox = os.path.join(self.d, "run", "inbox")
        os.makedirs(inbox, exist_ok=True)
        with open(os.path.join(inbox, tid + ".json"), "w") as f:
            json.dump(doc, f)

    def result(self, tid):
        with open(os.path.join(self.d, "run", "results", tid + ".json")) as f:
            return json.load(f)

    def test_a_worker_revoked_while_running_cannot_hand_in_a_result(self):
        cmd = self._write("slow.py", SLOW)
        self.drop("r1", {"id": "r1", "prompt": "work", "requires": ["cli"]})
        svc = Service(self.cfg(cmd))
        t = threading.Thread(target=svc.run, daemon=True)
        t.start()
        marker = None
        deadline = time.time() + 20
        while time.time() < deadline:
            for root, _dirs, files in os.walk(os.path.join(self.d, "run")):
                if "ran.marker" in files:
                    marker = root
                    break
            if marker:
                break
            time.sleep(0.02)
        self.assertIsNotNone(marker, "the worker never started")
        # Revoked while its attempt is in flight: it still holds a valid key.
        svc.revoked.add("cli-1")
        with open(os.path.join(marker, "release"), "w") as f:
            f.write("go")
        t.join(timeout=30)
        r = self.result("r1")
        self.assertEqual(r["status"], "failed", r)
        self.assertIn("revoked", r["error"])

    def test_revoking_after_acceptance_leaves_the_accepted_result_alone(self):
        cmd = self._write("quick.py", QUICK)
        self.drop("r2", {"id": "r2", "prompt": "work", "requires": ["cli"]})
        svc = Service(self.cfg(cmd))
        svc.run()
        self.assertEqual(self.result("r2")["status"], "completed")
        svc.revoked.add("cli-1")
        self.assertEqual(self.result("r2")["status"], "completed")


if __name__ == "__main__":
    unittest.main()
