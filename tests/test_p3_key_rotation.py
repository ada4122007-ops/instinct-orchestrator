"""Rotating the master secret: what changes, and what a rotation must not do.

There is one master and one derived key per worker, so rotating the master rotates
every worker's key. That is the supported rotation. What it must not do is let a
result signed under the old master be accepted afterwards, or leave an attempt in a
state nobody can explain.

An attempt that was already dispatched when the operator rotated keeps the key it was
given: the runner derives its key when it is built, so rotation applies from the next
service start. That is the behaviour documented here and pinned by the last test.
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
from orchestrator import workerlib  # noqa: E402
from orchestrator.service import Service  # noqa: E402
from orchestrator.workers import ProcessRunner  # noqa: E402

OLD = "master-old-5c81fa"
NEW = "master-new-2e77b0"
MASTER_ENV = "ORCH_TEST_AUTH_MASTER"

PROBE = """
import os, sys
sys.path.insert(0, %r)
from orchestrator.workerlib import main
def work(payload, spec):
    return {"env_key": os.environ.get("ORCH_WORKER_KEY", "")}
if __name__ == "__main__":
    raise SystemExit(main(work, auth_key=os.environ.get("ORCH_WORKER_KEY")))
""" % ROOT

SLOW = """
import os, sys, time
sys.path.insert(0, %r)
from orchestrator.workerlib import main
def work(payload, spec):
    with open(os.path.join(spec["dir"], "ran.marker"), "w") as f:
        f.write("ran")
    for _ in range(2000):
        if os.path.exists(os.path.join(spec["dir"], "release")):
            break
        time.sleep(0.01)
    return {"env_key": os.environ.get("ORCH_WORKER_KEY", "")}
if __name__ == "__main__":
    raise SystemExit(main(work, auth_key=os.environ.get("ORCH_WORKER_KEY")))
""" % ROOT


class RotationRefusalTests(unittest.TestCase):
    def test_a_result_signed_under_the_old_master_is_refused_after_rotation(self):
        d = tempfile.mkdtemp(prefix="orch-rotate-")
        self.addCleanup(shutil.rmtree, d, True)
        result_path = os.path.join(d, "result.json")
        old_key = workerlib.derive_key(OLD, "cli-1")
        doc = workerlib.sign({"ok": True, "result": {"answer": "old"},
                              "task_id": "t1", "attempt": 1, "worker_id": "cli-1",
                              "spec_digest": None}, old_key)
        with open(result_path, "w") as f:
            json.dump(doc, f)
        runner = ProcessRunner([sys.executable, "-c", "pass"], worker_id="cli-1",
                               auth_master=NEW)
        ctx = types.SimpleNamespace(stderr_path=os.path.join(d, "stderr.log"),
                                    result_path=result_path, task_id="t1", attempt=1)
        out = runner._read_result(ctx, 0)
        self.assertEqual(out.status, "failed")
        self.assertIn("mac mismatch", out.error)
        self.assertNotEqual(workerlib.derive_key(OLD, "cli-1"),
                            workerlib.derive_key(NEW, "cli-1"))


class RotationServiceTests(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="orch-rot-run-")
        os.environ[MASTER_ENV] = OLD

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

    def test_the_next_start_uses_the_rotated_master(self):
        cmd = self._write("probe.py", PROBE)
        self.drop("k1", {"id": "k1", "prompt": "work", "requires": ["cli"]})
        Service(self.cfg(cmd)).run()
        self.assertEqual(self.result("k1")["output"]["env_key"],
                         workerlib.derive_key(OLD, "cli-1"))
        os.environ[MASTER_ENV] = NEW
        self.drop("k2", {"id": "k2", "prompt": "work", "requires": ["cli"]})
        Service(self.cfg(cmd)).run()
        self.assertEqual(self.result("k2")["output"]["env_key"],
                         workerlib.derive_key(NEW, "cli-1"))
        self.assertNotEqual(self.result("k1")["output"]["env_key"],
                            self.result("k2")["output"]["env_key"])

    def test_an_attempt_in_flight_keeps_the_key_it_was_given(self):
        cmd = self._write("slow.py", SLOW)
        self.drop("k3", {"id": "k3", "prompt": "work", "requires": ["cli"]})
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
        os.environ[MASTER_ENV] = NEW  # rotated while the attempt is running
        with open(os.path.join(marker, "release"), "w") as f:
            f.write("go")
        t.join(timeout=30)
        r = self.result("k3")
        self.assertEqual(r["status"], "completed", r)
        self.assertEqual(r["output"]["env_key"], workerlib.derive_key(OLD, "cli-1"))


if __name__ == "__main__":
    unittest.main()
