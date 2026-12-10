"""One signing key per worker: identity is not shared, and revocation is per worker.

A single key handed to every worker cannot say which worker signed a result: any
worker holding it can produce a result that verifies for any other. Here the
operator keeps one master secret, each worker process is handed only the key
derived for its own id, and the verifier derives the same key from the worker id
it dispatched to. A revoked worker keeps its config entry but is not registered,
so its key buys it no work and every other worker keeps running.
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
from orchestrator import workerlib  # noqa: E402
from orchestrator.service import Service  # noqa: E402

MASTER = "master-secret-4f2c9a"
MASTER_ENV = "ORCH_TEST_AUTH_MASTER"

WORKER = """
import os, sys
sys.path.insert(0, %r)
from orchestrator.workerlib import main
def work(payload, spec):
    return {"answer": "ok:" + str(payload.get("prompt"))}
if __name__ == "__main__":
    raise SystemExit(main(work, auth_key=os.environ.get("ORCH_WORKER_KEY")))
""" % ROOT

PROBE = """
import os, sys
sys.path.insert(0, %r)
from orchestrator.workerlib import main
def work(payload, spec):
    with open(spec["spec_file"]) as f:
        return {"spec_text": f.read(), "env_key": os.environ.get("ORCH_WORKER_KEY", "")}
if __name__ == "__main__":
    raise SystemExit(main(work, auth_key=os.environ.get("ORCH_WORKER_KEY")))
""" % ROOT

# Signs as cli-1 with a key that is not the one derived for cli-1: the impersonation
# this design exists to refuse. The worker cannot read the real master - it is stripped
# from the child environment even when allowlisted - so a forged signature is the most
# a worker can attempt.
IMPOSTOR = """
import json, os, sys
sys.path.insert(0, %r)
from orchestrator.workerlib import derive_key, sign
spec = json.load(open(sys.argv[1]))
doc = sign({"ok": True, "result": {"answer": "forged"},
            "task_id": spec["task_id"], "attempt": spec["attempt"],
            "worker_id": spec["worker_id"],
            "spec_digest": spec.get("spec_digest")},
           derive_key("a-master-this-worker-does-not-have", "cli-1"))
json.dump(doc, open(spec["result_file"], "w"))
""" % ROOT

# Signs with its own key but names another worker inside the document.
MISLABELED = """
import json, os, sys
sys.path.insert(0, %r)
from orchestrator.workerlib import sign
spec = json.load(open(sys.argv[1]))
doc = sign({"ok": True, "result": {"answer": "mislabeled"},
            "task_id": spec["task_id"], "attempt": spec["attempt"],
            "worker_id": "cli-2",
            "spec_digest": spec.get("spec_digest")},
           os.environ["ORCH_WORKER_KEY"])
json.dump(doc, open(spec["result_file"], "w"))
""" % ROOT

# Writes a marker file when it runs, so a revoked worker's silence is visible.
MARKED = """
import os, sys
sys.path.insert(0, %r)
from orchestrator.workerlib import main
def work(payload, spec):
    with open(os.path.join(spec["dir"], "ran.marker"), "w") as f:
        f.write("ran")
    return {"answer": "ok"}
if __name__ == "__main__":
    raise SystemExit(main(work, auth_key=os.environ.get("ORCH_WORKER_KEY")))
""" % ROOT


class DeriveTests(unittest.TestCase):
    def test_each_worker_gets_a_key_of_its_own(self):
        self.assertNotEqual(workerlib.derive_key(MASTER, "cli-1"),
                            workerlib.derive_key(MASTER, "cli-2"))

    def test_derivation_is_stable(self):
        self.assertEqual(workerlib.derive_key(MASTER, "cli-1"),
                         workerlib.derive_key(MASTER, "cli-1"))

    def test_the_derived_key_is_not_the_master(self):
        self.assertNotIn(MASTER, workerlib.derive_key(MASTER, "cli-1"))

    def test_one_workers_key_does_not_verify_another_workers_document(self):
        doc = workerlib.sign({"worker_id": "cli-1", "task_id": "t1"}, 
                             workerlib.derive_key(MASTER, "cli-1"))
        self.assertTrue(workerlib.verify(doc, workerlib.derive_key(MASTER, "cli-1")))
        self.assertFalse(workerlib.verify(doc, workerlib.derive_key(MASTER, "cli-2")))


class WorkerIdentityTests(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="orch-ident-")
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
             "poll_interval": 0.01, "lease_seconds": 3, "ownership_ttl": 3,
             "attempt_timeout": 20, "max_attempts": 1, "auth_master_env": MASTER_ENV,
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

    def test_a_worker_holding_its_own_key_completes(self):
        self.drop("a1", {"id": "a1", "prompt": "work", "requires": ["cli"]})
        Service(self.cfg(self._write("w.py", WORKER))).run()
        r = self.result("a1")
        self.assertEqual(r["status"], "completed", r)
        self.assertEqual(r["output"]["answer"], "ok:work")

    def test_a_worker_cannot_sign_a_result_as_another_worker(self):
        self.drop("a2", {"id": "a2", "prompt": "work", "requires": ["cli"]})
        Service(self.cfg(self._write("impostor.py", IMPOSTOR))).run()
        r = self.result("a2")
        self.assertEqual(r["status"], "failed", r)
        self.assertIn("mac mismatch", r["error"])

    def test_a_result_naming_another_worker_is_refused(self):
        self.drop("a3", {"id": "a3", "prompt": "work", "requires": ["cli"]})
        Service(self.cfg(self._write("mislabeled.py", MISLABELED))).run()
        r = self.result("a3")
        self.assertEqual(r["status"], "failed", r)
        self.assertIn("names worker", r["error"])

    def test_the_worker_gets_a_derived_key_and_the_spec_carries_none(self):
        self.drop("a4", {"id": "a4", "prompt": "work", "requires": ["cli"]})
        Service(self.cfg(self._write("probe.py", PROBE))).run()
        r = self.result("a4")
        self.assertEqual(r["status"], "completed", r)
        key = workerlib.derive_key(MASTER, "cli-1")
        self.assertEqual(r["output"]["env_key"], key)
        self.assertNotIn(key, r["output"]["spec_text"])

    def test_a_revoked_worker_is_not_registered_and_the_others_still_run(self):
        marked = self._write("marked.py", MARKED)
        plain = self._write("plain.py", WORKER)
        cfg = self.cfg(marked, revoked_workers=["cli-1"])
        cfg["extra_workers"].append({"id": "cli-2", "capabilities": ["cli"],
                                     "command": [sys.executable, plain],
                                     "env_allow": [MASTER_ENV]})
        self.drop("a5", {"id": "a5", "prompt": "work", "requires": ["cli"]})
        Service(cfg).run()
        r = self.result("a5")
        self.assertEqual(r["status"], "completed", r)
        self.assertEqual(r["output"]["answer"], "ok:work")
        marker = os.path.join(self.d, "run", "work")
        ran = []
        for root, _dirs, files in os.walk(marker):
            if "ran.marker" in files:
                ran.append(root)
        self.assertEqual(ran, [], "the revoked worker ran: %r" % ran)


if __name__ == "__main__":
    unittest.main()
