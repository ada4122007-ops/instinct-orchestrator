"""The scheduled run must never publish the room's plaintext.

A workflow is configuration, so it is checked by reading it: the seal step, the key
check and the staging directory are what make a public state branch acceptable, and a
later edit that removes one of them should fail here rather than in production.
"""
import os
import stat
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import tg_support  # noqa: E402

WORKFLOW = os.path.join(tg_support.REPO, ".github", "workflows", "telegram-room.yml")
CRYPTO = os.path.join(tg_support.REPO, "scripts", "telegram_state_crypto.sh")
RUNNER = os.path.join(tg_support.REPO, "scripts", "telegram_room_run.sh")


def read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.text = read(WORKFLOW)

    def test_the_run_refuses_without_a_key(self):
        self.assertIn("TG_STATE_KEY is not set", self.text)
        self.assertIn("exit 1", self.text)

    def test_a_short_key_is_refused(self):
        self.assertIn("shorter than 32 characters", self.text)

    def test_the_snapshot_is_sealed_before_it_is_committed(self):
        self.assertIn('telegram_state_crypto.sh seal "$STATE_DIR"', self.text)
        self.assertIn('--work-tree="$SEALED"', self.text)

    def test_restoring_goes_through_the_same_script(self):
        self.assertIn('telegram_state_crypto.sh open', self.text)

    def test_a_branch_without_a_sealed_snapshot_is_not_guessed_at(self):
        self.assertIn("carries no sealed snapshot", self.text)

    def test_one_poller_is_enforced_by_a_concurrency_group(self):
        self.assertIn("group: telegram-room", self.text)
        self.assertIn("cancel-in-progress: false", self.text)

    def test_the_window_is_as_short_as_the_platform_allows(self):
        # 5 minutes is GitHub's minimum cron interval; the window has to end inside it.
        self.assertIn('cron: "*/5 * * * *"', self.text)
        self.assertIn("budget_seconds", self.text)
        self.assertIn('default: "280"', self.text)
        self.assertIn("timeout-minutes: 15", self.text)

    def test_an_idle_window_does_not_commit_state(self):
        self.assertIn("steps.ckpt.outputs.save == '1'", self.text)
        self.assertIn("GITHUB_RUN_NUMBER % 3", self.text)
        self.assertIn("nothing happened in this window", self.text)

    def test_the_key_is_a_secret_and_the_room_id_is_a_variable(self):
        self.assertIn("secrets.TG_STATE_KEY", self.text)
        self.assertIn("secrets.TELEGRAM_ROOM_BOT_TOKEN", self.text)
        self.assertIn("vars.TG_ALLOWED_CHATS", self.text)

    def test_the_workflow_checks_its_own_logs_for_secrets(self):
        self.assertIn("Check no secret reached the log", self.text)


class ScriptTests(unittest.TestCase):
    def test_the_crypto_script_is_executable(self):
        mode = os.stat(CRYPTO).st_mode
        self.assertTrue(mode & stat.S_IXUSR)

    def test_the_run_script_is_executable(self):
        mode = os.stat(RUNNER).st_mode
        self.assertTrue(mode & stat.S_IXUSR)

    def test_the_crypto_script_refuses_a_missing_key_itself(self):
        text = read(CRYPTO)
        self.assertIn("TG_STATE_KEY is not set", text)
        self.assertIn("openssl dgst -sha256 -hmac", text)   # encrypt-then-MAC

    def test_the_run_script_never_puts_the_token_in_a_file_under_state(self):
        text = read(RUNNER)
        self.assertIn('"token_env": token_env', text)
        self.assertNotIn('"token":', text)


if __name__ == "__main__":
    unittest.main()
