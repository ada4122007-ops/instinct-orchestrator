"""The master secret stays in the orchestrator process.

Leaking one worker's derived key is bad; leaking the master is worse, because every
worker's key can be re-derived from it. So the master is checked from the outside:
it must not be in a worker's environment, in the spec a worker reads, in an error
message, in a traceback, in a result file, in a log, or anywhere under the run
directory after a service has started, failed work and shut down.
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
from orchestrator.service import ConfigError, Service  # noqa: E402

MASTER = "master-secret-7b41cd-never-print-me"
MASTER_ENV = "ORCH_TEST_AUTH_MASTER"

PROBE = """
import os, sys
sys.path.insert(0, %r)
from orchestrator.workerlib import main
def work(payload, spec):
    with open(spec["spec_file"]) as f:
        spec_text = f.read()
    return {"env": dict(os.environ), "spec_text": spec_text,
            "argv": list(sys.argv)}
if __name__ == "__main__":
    raise SystemExit(main(work, auth_key=os.environ.get("ORCH_WORKER_KEY")))
""" % ROOT

# Crashes with a traceback: the stderr tail is what a post-mortem reads.
CRASH = """
import os, sys
sys.path.insert(0, %r)
raise RuntimeError("worker exploded; env has %%d entries" %% len(os.environ))
""" % ROOT

# Claims success but writes something that is not a result document.
GARBAGE = """
import os, sys
spec_path = sys.argv[1]
import json
spec = json.load(open(spec_path))
open(spec["result_file"], "w").write("not json at all")
"""


class MasterSecrecyTests(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="orch-secret-")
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

    def _run_files(self):
        root = os.path.join(self.d, "run")
        for base, _dirs, files in os.walk(root):
            for name in files:
                yield os.path.join(base, name)

    def test_the_master_is_not_in_the_workers_environment_or_spec(self):
        self.drop("s1", {"id": "s1", "prompt": "probe", "requires": ["cli"]})
        Service(self.cfg(self._write("probe.py", PROBE))).run()
        r = self.result("s1")
        self.assertEqual(r["status"], "completed", r)
        env = r["output"]["env"]
        # The variable name may be inherited if the operator allows it, but never the
        # value: that is the difference between a name and the secret itself.
        for key, value in env.items():
            self.assertNotIn(MASTER, value, "master leaked into env %r" % (key,))
        self.assertNotIn(MASTER_ENV, env,
                         "the master variable reached the worker despite the allowlist")
        self.assertNotIn(MASTER, r["output"]["spec_text"])
        self.assertNotIn(MASTER, json.dumps(r["output"]["argv"]))

    def test_a_crash_traceback_does_not_carry_the_master(self):
        self.drop("s2", {"id": "s2", "prompt": "boom", "requires": ["cli"]})
        Service(self.cfg(self._write("crash.py", CRASH))).run()
        r = self.result("s2")
        self.assertEqual(r["status"], "failed", r)
        blob = json.dumps(r)
        self.assertNotIn(MASTER, blob)
        for path in self._run_files():
            with open(path, "rb") as f:
                data = f.read()
            self.assertNotIn(MASTER.encode(), data,
                             "master found in %s" % os.path.relpath(path, self.d))

    def test_no_file_under_the_run_directory_holds_the_master(self):
        self.drop("s3", {"id": "s3", "prompt": "garbage", "requires": ["cli"]})
        Service(self.cfg(self._write("garbage.py", GARBAGE))).run()
        r = self.result("s3")
        self.assertEqual(r["status"], "failed", r)
        self.assertIn("malformed", r["error"])
        for path in self._run_files():
            with open(path, "rb") as f:
                data = f.read()
            self.assertNotIn(MASTER.encode(), data,
                             "master found in %s" % os.path.relpath(path, self.d))

    def test_a_config_error_names_the_variable_and_not_the_secret(self):
        os.environ[MASTER_ENV] = "zz9"
        try:
            Service(self.cfg(self._write("probe.py", PROBE))).run()
        except ConfigError as e:
            self.assertIn(MASTER_ENV, str(e))
            self.assertNotIn("zz9", str(e))
        else:
            self.fail("a too-short master was accepted")


if __name__ == "__main__":
    unittest.main()
