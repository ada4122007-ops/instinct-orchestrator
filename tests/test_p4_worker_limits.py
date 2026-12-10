"""Resource limits for worker processes.

A worker is untrusted code from the orchestrator's point of view: it can spin, it can
allocate, it can write until the disk is full. These tests pin the limits that stop
that, and - just as important - that a worker without limits keeps the behaviour it
has today.
"""
import json
import os
import shutil
import sys
import tempfile
import textwrap
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
from orchestrator.service import Service  # noqa: E402
from orchestrator.workers import normalize_limits  # noqa: E402

MASTER = "master-secret-lim-42"
MASTER_ENV = "ORCH_TEST_AUTH_MASTER"

QUICK = """
import os, sys
sys.path.insert(0, %r)
from orchestrator.workerlib import main
def work(payload, spec):
    return {"answer": "ok"}
if __name__ == "__main__":
    raise SystemExit(main(work, auth_key=os.environ.get("ORCH_WORKER_KEY")))
""" % ROOT

HOG = """
import os, sys
sys.path.insert(0, %r)
from orchestrator.workerlib import main
def work(payload, spec):
    blocks = []
    for _ in range(200):
        blocks.append(bytearray(8 * 1024 * 1024))
    return {"answer": "allocated"}
if __name__ == "__main__":
    raise SystemExit(main(work, auth_key=os.environ.get("ORCH_WORKER_KEY")))
""" % ROOT

SPIN = """
import os, sys, time
sys.path.insert(0, %r)
from orchestrator.workerlib import main
def work(payload, spec):
    end = time.time() + 30
    while time.time() < end:
        pass
    return {"answer": "spun"}
if __name__ == "__main__":
    raise SystemExit(main(work, auth_key=os.environ.get("ORCH_WORKER_KEY")))
""" % ROOT

WRITER = """
import os, sys
sys.path.insert(0, %r)
from orchestrator.workerlib import main
def work(payload, spec):
    with open(os.path.join(spec["dir"], "big.bin"), "wb") as f:
        for _ in range(200):
            f.write(b"x" * 65536)
            f.flush()
    return {"answer": "wrote"}
if __name__ == "__main__":
    raise SystemExit(main(work, auth_key=os.environ.get("ORCH_WORKER_KEY")))
""" % ROOT


BOOM = """
import os, sys
sys.path.insert(0, %r)
from orchestrator.workerlib import main
def work(payload, spec):
    raise RuntimeError("boom from the worker")
if __name__ == "__main__":
    raise SystemExit(main(work, auth_key=os.environ.get("ORCH_WORKER_KEY")))
""" % ROOT


class LimitValidationTests(unittest.TestCase):
    def test_an_unknown_limit_is_refused(self):
        with self.assertRaises(ValueError):
            normalize_limits({"cpu_second": 5})

    def test_a_non_positive_limit_is_refused(self):
        for bad in (0, -1, "5", 1.5, True):
            with self.assertRaises(ValueError):
                normalize_limits({"cpu_seconds": bad})

    def test_no_limits_means_no_limits(self):
        self.assertEqual(normalize_limits(None), {})
        self.assertEqual(normalize_limits({}), {})


class WorkerLimitTests(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="orch-limits-")
        os.environ[MASTER_ENV] = MASTER

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)
        os.environ.pop(MASTER_ENV, None)

    def _write(self, name, src):
        path = os.path.join(self.d, name)
        with open(path, "w") as f:
            f.write(textwrap.dedent(src))
        return path

    def worker(self, wid, command, caps, **kw):
        entry = {"id": wid, "capabilities": caps, "command": [sys.executable, command],
                 "env_allow": [MASTER_ENV]}
        entry.update(kw)
        return entry

    def cfg(self, workers, **kw):
        c = {"base_dir": os.path.join(self.d, "run"), "exit_when_idle": True,
             "poll_interval": 0.01, "lease_seconds": 10, "ownership_ttl": 10,
             "attempt_timeout": 40, "max_attempts": 1, "auth_master_env": MASTER_ENV,
             "extra_workers": workers}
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

    def test_a_worker_without_limits_still_completes(self):
        cmd = self._write("quick.py", QUICK)
        self.drop("l1", {"id": "l1", "prompt": "work", "requires": ["cli"]})
        Service(self.cfg([self.worker("cli-1", cmd, ["cli"])])).run()
        self.assertEqual(self.result("l1")["status"], "completed")

    def test_a_memory_hog_is_stopped(self):
        cmd = self._write("hog.py", HOG)
        self.drop("l2", {"id": "l2", "prompt": "work", "requires": ["cli"]})
        Service(self.cfg([self.worker("cli-1", cmd, ["cli"],
                                      limits={"address_space_bytes": 128 * 1024 * 1024})])).run()
        r = self.result("l2")
        self.assertEqual(r["status"], "failed", r)

    def test_a_cpu_spinner_is_stopped(self):
        cmd = self._write("spin.py", SPIN)
        self.drop("l3", {"id": "l3", "prompt": "work", "requires": ["cli"]})
        Service(self.cfg([self.worker("cli-1", cmd, ["cli"],
                                      limits={"cpu_seconds": 1})])).run()
        r = self.result("l3")
        self.assertEqual(r["status"], "failed", r)

    def test_a_worker_writing_without_bound_is_stopped(self):
        cmd = self._write("writer.py", WRITER)
        self.drop("l4", {"id": "l4", "prompt": "work", "requires": ["cli"]})
        Service(self.cfg([self.worker("cli-1", cmd, ["cli"],
                                      limits={"file_bytes": 64 * 1024})])).run()
        r = self.result("l4")
        self.assertEqual(r["status"], "failed", r)

    def test_a_workers_own_failure_keeps_its_error_and_kind(self):
        # A worker that reports a failure is still the worker that ran the attempt: its
        # report must be read, not refused as an unsigned document.
        cmd = self._write("boom.py", BOOM)
        self.drop("l7", {"id": "l7", "prompt": "work", "requires": ["cli"]})
        Service(self.cfg([self.worker("cli-1", cmd, ["cli"])])).run()
        r = self.result("l7")
        self.assertEqual(r["status"], "failed", r)
        self.assertIn("boom from the worker", r["error"])
        self.assertNotIn("mac mismatch", r["error"])

    def test_hitting_the_memory_limit_reports_the_memory_error(self):
        cmd = self._write("hog.py", HOG)
        self.drop("l8", {"id": "l8", "prompt": "work", "requires": ["cli"]})
        Service(self.cfg([self.worker("cli-1", cmd, ["cli"],
                                      limits={"address_space_bytes": 128 * 1024 * 1024})])).run()
        r = self.result("l8")
        self.assertEqual(r["status"], "failed", r)
        self.assertIn("MemoryError", r["error"])

    def test_a_limit_applies_to_one_worker_and_not_the_others(self):
        hog = self._write("hog.py", HOG)
        quick = self._write("quick.py", QUICK)
        self.drop("l5", {"id": "l5", "prompt": "work", "requires": ["hog"]})
        self.drop("l6", {"id": "l6", "prompt": "work", "requires": ["free"]})
        Service(self.cfg([
            self.worker("cli-hog", hog, ["hog"],
                        limits={"address_space_bytes": 128 * 1024 * 1024}),
            self.worker("cli-free", quick, ["free"]),
        ])).run()
        self.assertEqual(self.result("l5")["status"], "failed")
        self.assertEqual(self.result("l6")["status"], "completed")


if __name__ == "__main__":
    unittest.main()
