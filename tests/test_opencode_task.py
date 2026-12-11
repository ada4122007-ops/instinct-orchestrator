"""The opencode task script: a branch, a commit, a push - and never main.

The owner's rule is that the room may change code and open branches, while merging
to main waits for his yes. These tests hold that with a real git repository and a
fake opencode binary: the work lands on a branch, main does not move, and the
script has no merge step to call.
"""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(REPO, "scripts", "opencode_task.sh")


def run(cmd, cwd, env=None):
    return subprocess.run(cmd, cwd=cwd, shell=True, capture_output=True, text=True,
                          env=env or os.environ.copy())


class OpenCodeTaskTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.work = os.path.join(self.dir, "repo")
        self.remote = os.path.join(self.dir, "remote.git")
        os.makedirs(self.work)
        run("git init -q --bare %s" % self.remote, self.dir)
        run("git init -q -b main", self.work)
        run("git config user.email t@e && git config user.name t", self.work)
        with open(os.path.join(self.work, "README.md"), "w") as f:
            f.write("hello\n")
        run("git add -A && git commit -q -m first", self.work)
        run("git remote add origin %s" % self.remote, self.work)
        run("git push -q origin main", self.work)
        # a fake opencode that edits a file and prints something
        self.bin = os.path.join(self.dir, "bin")
        os.makedirs(self.bin)
        fake = os.path.join(self.bin, "opencode")
        with open(fake, "w") as f:
            f.write('#!/bin/sh\necho "worked on: $*" \necho "new line" >> README.md\n')
        os.chmod(fake, 0o755)
        self.env = os.environ.copy()
        self.env["PATH"] = self.bin + os.pathsep + self.env.get("PATH", "")

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_the_work_lands_on_a_branch_and_main_does_not_move(self):
        before = run("git rev-parse main", self.work).stdout.strip()
        r = run("sh %s 'add a line to the readme'" % SCRIPT, self.work, env=self.env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("branch: agent/opencode-", r.stdout)
        branches = run("git branch --list", self.work).stdout
        self.assertIn("agent/opencode-", branches)
        self.assertEqual(run("git rev-parse main", self.work).stdout.strip(), before)
        # the branch was pushed to the remote, main there is untouched too
        remote_branches = run("git --git-dir=%s branch --list" % self.remote, self.dir).stdout
        self.assertIn("agent/opencode-", remote_branches)
        self.assertEqual(run("git show main:README.md", self.work).stdout, "hello\n")
        branch = [l.split("branch: ", 1)[1].strip() for l in r.stdout.splitlines()
                  if l.startswith("branch: ")][0]
        self.assertIn("new line", run("git show %s:README.md" % branch, self.work).stdout)

    def test_the_script_has_no_way_to_put_anything_on_main(self):
        with open(SCRIPT) as f:
            body = f.read()
        self.assertNotIn("git merge", body)
        self.assertNotIn("push origin main", body)
        self.assertNotIn("push -q origin main", body)

    def test_an_empty_task_is_refused(self):
        r = run("sh %s ''" % SCRIPT, self.work, env=self.env)
        self.assertNotEqual(r.returncode, 0)


if __name__ == "__main__":
    unittest.main()
