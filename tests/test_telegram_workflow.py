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
        # Sealing moved into the checkpoint script, which both the session and the end
        # of the run call; the workflow must not commit a plaintext tree itself.
        self.assertIn("CHECKPOINT_CMD", self.text)
        checkpoint = read(os.path.join(tg_support.REPO, "scripts",
                                       "telegram_room_checkpoint.sh"))
        self.assertIn('sh "$CRYPTO" seal', checkpoint)
        self.assertIn('git --work-tree="$work" add state.tar.gz.enc', checkpoint)

    def test_restoring_goes_through_the_same_script(self):
        self.assertIn('telegram_state_crypto.sh open', self.text)

    def test_a_branch_without_a_sealed_snapshot_is_not_guessed_at(self):
        self.assertIn("carries no sealed snapshot", self.text)

    def test_one_poller_is_enforced_by_a_concurrency_group(self):
        self.assertIn("group: telegram-room", self.text)
        self.assertIn("cancel-in-progress: false", self.text)

    def test_it_is_one_long_session_per_six_hours(self):
        # GitHub's scheduler delivers ticks minutes late, so a short window on a tight
        # cron answers late or not at all; one long session does not depend on the cron.
        self.assertIn('cron: "0 */6 * * *"', self.text)
        self.assertIn("timeout-minutes: 340", self.text)
        self.assertIn("session_seconds", self.text)
        self.assertIn('default: "19800"', self.text)

    def test_the_session_checkpoints_itself_while_it_runs(self):
        self.assertIn("CHECKPOINT_EVERY", self.text)
        self.assertIn("CHECKPOINT_CMD", self.text)
        self.assertIn("telegram_room_checkpoint.sh", self.text)
        self.assertNotIn("steps.ckpt.outputs.save", self.text)

    def test_the_key_is_a_secret_and_the_room_id_is_a_variable(self):
        self.assertIn("secrets.TG_STATE_KEY", self.text)
        self.assertIn("secrets.TELEGRAM_ROOM_BOT_TOKEN", self.text)
        self.assertIn("vars.TG_ALLOWED_CHATS", self.text)

    def test_the_workflow_checks_its_own_logs_for_secrets(self):
        self.assertIn("Check no secret reached the log", self.text)


class ScriptTests(unittest.TestCase):
    def test_the_run_script_handles_a_kill_cleanly(self):
        text = read(RUNNER)
        self.assertIn("trap on_signal TERM INT", text)
        self.assertIn("interrupted=1", text)
        self.assertIn("FINAL=1", text)          # the last checkpoint is a clean one

    def test_the_checkpoint_script_refuses_without_a_key(self):
        text = read(os.path.join(tg_support.REPO, "scripts",
                                 "telegram_room_checkpoint.sh"))
        self.assertIn("TG_STATE_KEY is not set", text)
        self.assertIn("git push --force", text)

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

    def test_the_public_job_log_never_carries_the_rooms_words(self):
        # The tail of the room log used to go straight to stdout, which on a public
        # repository means anyone can read what the room said.
        text = read(RUNNER)
        self.assertIn("telegram_room_log_summary.py", text)
        self.assertNotIn('tail -n 25 "$LOG"', text)

    def test_the_log_summary_drops_text_and_keeps_the_message_id(self):
        sys.path.insert(0, os.path.join(tg_support.REPO, "scripts"))
        import telegram_room_log_summary as summary

        lines = [
            '{"event": "sent", "chat_id": -100, "message_id": 94, "text": "private words"}',
            '{"event": "routed", "kind": "leader", "chat_id": -100, "message_id": 93}',
            'checkpointing: 4 update(s) this window',
            '{"event": "failed", "reason": "boom", "trace": "private words"}',
            'not json at all private words',
        ]
        rows = summary.summarise(lines, 25)
        self.assertEqual([r["event"] for r in rows], ["sent", "routed", "failed"])
        self.assertEqual(rows[0]["message_id"], 94)
        for row in rows:
            for value in row.values():
                self.assertNotIn("private words", str(value))
            self.assertNotIn("text", row)
            self.assertNotIn("trace", row)


if __name__ == "__main__":
    unittest.main()
