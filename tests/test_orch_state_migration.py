"""The service's own state branch must be sealed the same way the room's is.

Two things are checked here: that the scheduled workflow still refuses to run without
its key and never reads or writes plaintext state, and that the one-time migration
actually removes the plaintext from the branch tip while keeping the data recoverable.
The migration test runs against a throwaway repository, so it exercises the real script
with real git and real openssl and touches nothing of the owner's.
"""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import tg_support  # noqa: E402

WORKFLOW = os.path.join(tg_support.REPO, ".github", "workflows", "orchestrator-scheduled.yml")
MIGRATE = os.path.join(tg_support.REPO, "scripts", "orch_state_migrate.sh")
CRYPTO = os.path.join(tg_support.REPO, "scripts", "telegram_state_crypto.sh")

PLAINTEXT = {
    "data/db/state.db": b"SQLite format 3\x00" + b"x" * 2048,
    "data/inbox/accepted/what-is-7-times-8.json": b'{"task_id": "what-is-7-times-8"}\n',
    "data/results/queue-7-times-8.json": b'{"answer": "56"}\n',
    "data/status.json": b'{"last_run": "2026-12-11T00:47:00Z"}\n',
}


def read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def git(cwd, *args, **kwargs):
    return subprocess.run(("git",) + args, cwd=cwd, capture_output=True, text=True, **kwargs)


def git_blob(cwd, spec, dest):
    """Copy a blob out of git byte for byte; the snapshot is not text."""
    with open(dest, "wb") as f:
        result = subprocess.run(("git", "cat-file", "blob", spec), cwd=cwd, stdout=f,
                                stderr=subprocess.PIPE)
    if result.returncode != 0:
        raise AssertionError(result.stderr.decode("utf-8", "replace"))


@unittest.skipUnless(shutil.which("git") and shutil.which("openssl"), "needs git and openssl")
class MigrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="orch-migrate-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.remote = os.path.join(self.tmp, "remote.git")
        self.work = os.path.join(self.tmp, "work")
        self.key = "k" * 40
        git(self.tmp, "init", "--bare", "-q", self.remote)

        seed = os.path.join(self.tmp, "seed")
        os.makedirs(seed)
        git(seed, "init", "-q")
        git(seed, "checkout", "-q", "-b", "orchestrator-state")
        git(seed, "config", "user.email", "seed@example.invalid")
        git(seed, "config", "user.name", "seed")
        for rel, body in PLAINTEXT.items():
            path = os.path.join(seed, rel)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "wb") as f:
                f.write(body)
        git(seed, "add", "-A")
        git(seed, "commit", "-q", "-m", "plaintext state")
        self.plain_sha = git(seed, "rev-parse", "HEAD").stdout.strip()
        git(seed, "push", "-q", self.remote, "orchestrator-state")
        git(self.tmp, "clone", "-q", self.remote, self.work)

    def migrate(self, key=None, dry_run=False):
        env = dict(os.environ)
        env.pop("ORCH_STATE_KEY", None)
        env.update({"REPO": self.work, "CRYPTO": CRYPTO, "BRANCH": "orchestrator-state"})
        if key is not None:
            env["ORCH_STATE_KEY"] = key
        if dry_run:
            env["DRY_RUN"] = "1"
        return subprocess.run(("sh", MIGRATE), env=env, capture_output=True, text=True)

    def tip_files(self):
        git(self.work, "fetch", "-q", "origin")
        out = git(self.work, "ls-tree", "-r", "--name-only", "origin/orchestrator-state")
        return [line for line in out.stdout.splitlines() if line]

    def test_no_key_no_run(self):
        result = self.migrate()
        self.assertEqual(result.returncode, 2)
        self.assertIn("ORCH_STATE_KEY is not set", result.stderr)
        self.assertIn("data/db/state.db", self.tip_files())

    def test_a_short_key_is_refused(self):
        result = self.migrate(key="too-short")
        self.assertEqual(result.returncode, 2)
        self.assertIn("shorter than 32 characters", result.stderr)

    def test_a_dry_run_changes_nothing(self):
        before = git(self.work, "rev-parse", "origin/orchestrator-state").stdout.strip()
        result = self.migrate(key=self.key, dry_run=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("would force-push", result.stdout)
        after = git(self.work, "rev-parse", "origin/orchestrator-state").stdout.strip()
        self.assertEqual(before, after)

    def test_the_migration_leaves_only_the_sealed_snapshot(self):
        result = self.migrate(key=self.key)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(sorted(self.tip_files()),
                         ["state.tar.gz.enc", "state.tar.gz.enc.hmac"])

    def test_the_sealed_snapshot_opens_back_to_the_same_bytes(self):
        self.assertEqual(self.migrate(key=self.key).returncode, 0)
        sealed = os.path.join(self.tmp, "sealed")
        os.makedirs(sealed)
        for name in ("state.tar.gz.enc", "state.tar.gz.enc.hmac"):
            git_blob(self.work, "origin/orchestrator-state:" + name,
                     os.path.join(sealed, name))
        out = os.path.join(self.tmp, "restored")
        os.makedirs(out)
        env = dict(os.environ, TG_STATE_KEY=self.key)
        result = subprocess.run(
            ("sh", CRYPTO, "open", os.path.join(sealed, "state.tar.gz.enc"), out),
            env=env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        for rel, body in PLAINTEXT.items():
            with open(os.path.join(out, rel), "rb") as f:
                self.assertEqual(f.read(), body, rel)

    def test_a_wrong_key_does_not_open_it(self):
        self.assertEqual(self.migrate(key=self.key).returncode, 0)
        sealed = os.path.join(self.tmp, "sealed")
        os.makedirs(sealed)
        for name in ("state.tar.gz.enc", "state.tar.gz.enc.hmac"):
            git_blob(self.work, "origin/orchestrator-state:" + name,
                     os.path.join(sealed, name))
        out = os.path.join(self.tmp, "nope")
        os.makedirs(out)
        env = dict(os.environ, TG_STATE_KEY="z" * 40)
        result = subprocess.run(
            ("sh", CRYPTO, "open", os.path.join(sealed, "state.tar.gz.enc"), out),
            env=env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 2)
        self.assertIn("failed its MAC", result.stderr)

    def test_running_it_twice_is_harmless(self):
        self.assertEqual(self.migrate(key=self.key).returncode, 0)
        again = self.migrate(key=self.key)
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertIn("already sealed", again.stdout)


class ScheduledWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.text = read(WORKFLOW)

    def test_the_workflow_points_at_a_fresh_sealed_branch(self):
        # A new branch starts with the sealed snapshot from the first run; the old
        # plaintext branch is neither read nor written.
        self.assertIn("STATE_BRANCH: orchestrator-state-sealed", self.text)

    def test_the_run_refuses_without_the_state_key(self):
        self.assertIn("ORCH_STATE_KEY is not set", self.text)
        self.assertIn("shorter than 32 characters", self.text)

    def test_restoring_goes_through_the_crypto_script(self):
        self.assertIn('telegram_state_crypto.sh open "$SEALED/state.tar.gz.enc"', self.text)

    def test_plaintext_on_the_branch_is_refused_not_read(self):
        self.assertIn("carries no sealed snapshot", self.text)

    def test_the_snapshot_is_sealed_before_it_is_committed(self):
        self.assertIn('telegram_state_crypto.sh seal "$STATE_DIR"', self.text)
        self.assertIn('--work-tree="$SEALED"', self.text)

    def test_the_key_comes_from_secrets(self):
        self.assertIn("secrets.ORCH_STATE_KEY", self.text)

    def test_the_key_is_checked_against_the_log(self):
        self.assertIn("ORCH_STATE_KEY; do", self.text)

    def test_the_results_artifact_is_sealed(self):
        self.assertIn('"$RUNNER_TEMP/results.tar.gz.enc"', self.text)
        self.assertNotIn("orchestrator-state/data/results\n", self.text)

    def test_the_state_key_is_not_the_room_key(self):
        self.assertNotIn("TG_STATE_KEY", self.text.split("ORCH_STATE_KEY")[0])


class MigrationScriptTests(unittest.TestCase):
    def test_the_script_is_executable(self):
        self.assertTrue(os.stat(MIGRATE).st_mode & 0o100)

    def test_it_verifies_before_it_pushes(self):
        text = read(MIGRATE)
        verify = text.index("diff -r")
        push = text.index("git -C \"$REPO\" push --force")
        self.assertLess(verify, push)

    def test_it_never_pushes_without_a_key(self):
        self.assertIn("refusing to migrate a state branch without a key", read(MIGRATE))


if __name__ == "__main__":
    unittest.main()
