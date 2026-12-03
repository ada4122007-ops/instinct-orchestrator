# Deploying the orchestrator on a plain Linux box

Needs: Linux, POSIX `sh`, Python 3.8+ (stdlib only). No internet is needed to run it
(the mock model works offline; Gemini needs outbound HTTPS and a key).

## 1. Install
    tar xzf p2-orchestrator-*.tar.gz -C ~/src/orch && cd ~/src/orch
    python3 -m unittest discover tests        # optional, ~1 min on a slow box
    sh deploy/install.sh --prefix ~/orchestrator

`--mode auto` (default) uses systemd if the machine runs it (root: system unit; other
users: user unit), otherwise the shell supervisor. Force with `--mode systemd|shell`.
The script copies the code to PREFIX/app, writes PREFIX/config.json and
PREFIX/orchestrator.env (kept if they already exist), starts the service and waits up to
30 s for a heartbeat. It prints `VERIFIED: service is alive` or exits non-zero.
User-level systemd units stop at logout unless you run `loginctl enable-linger $USER`.

## 2. Use it
    cd PREFIX/app
    python3 -m orchestrator.submit "What is 2+2?" --config PREFIX/config.json
    python3 -m orchestrator.status --config PREFIX/config.json          # human view
    python3 -m orchestrator.status --config PREFIX/config.json --json   # machine view
    python3 -m orchestrator.status --config PREFIX/config.json --check  # exit 0 only if alive
Results appear in PREFIX/data/results/<id>.json. `submit` options: `--id`, `--max-attempts`,
`--expected-answer` (the task fails unless the model's answer equals it).
Validation errors print `error: ...` and exit 2; nothing is written.

## 3. Config fields (PREFIX/config.json)
| field | default | meaning |
|---|---|---|
| base_dir | "." | holds db/, inbox/, results/, work/, status.json. Use an absolute path |
| model | auto | auto = Gemini only if GEMINI_API_KEY is set, else mock; or mock / gemini |
| workers | 2 | concurrent model workers |
| max_queue | 50 | queued+running above this: files wait in inbox/ (backpressure) |
| max_tasks_per_run | 1000 | hard cap per process run; the run drains then exits (supervisor restarts it) |
| attempt_timeout | 60 | seconds per attempt |
| max_attempts | 3 | attempts per task unless the task sets its own |
| lease_seconds | 30 | task lease; ownership TTL defaults to max(30, 3x this) |
| ownership_ttl | auto | seconds a dead owner blocks a restart |
| shutdown_grace | 10 | seconds SIGTERM waits for in-flight work before re-queueing it |
| exit_when_idle | false | exit when nothing is left (batch use; leave false for a daemon) |
| poll_interval | 0.05 | loop sleep |
| gemini_model | gemini-3.1-flash-lite | Gemini model name; env GEMINI_MODEL also works |
| mock_reply, mock_delay | none, 0 | mock model reply text and delay (testing) |
An `extra_workers` entry may also name `"secrets": {"ENV_NAME": "/abs/path"}`. The file is
read when a task is dispatched, handed to that worker process in its environment only (never
in the spec, a log or a result), and the value is added to the redaction set. A missing or
relative path fails at startup, not on the first task.

Unknown keys are rejected at startup. API key: put `GEMINI_API_KEY=...` in
PREFIX/orchestrator.env (mode 600), then restart. Never put it in config.json.

## 4. Confirm it is running
`status --check` prints `OK pid N`. The heartbeat in status.json must be under 15 s old.
Shell mode: `cat PREFIX/supervisor.pid`, `tail PREFIX/data/service.log`.
systemd: `systemctl [--user] status orchestrator`, `journalctl [--user] -u orchestrator -n 50`.

## 5. Stop
    sh PREFIX/stop.sh
Sends SIGTERM: intake stops, in-flight work gets `shutdown_grace` seconds, leftovers are
re-queued (not failed), then it exits. The supervisor escalates to SIGKILL after 30 s.
Nothing is lost either way: state is in SQLite and a restart resumes.

## 6. Slow machine, killed process
- The supervisor/systemd restarts a dead service after 2 s (shell supervisor backs off up to 60 s while it crashes quickly).
- After `kill -9` or power loss the old owner's lease must expire first, so the restart idles up
  to the ownership TTL (30 s by default) before resuming. That is expected, not a hang.
- Raise `attempt_timeout` on a slow machine, or tasks fail as `timeout`.

## 7. Reading a failure
1. `status` shows failure kinds and the last failed task. Details: `results/<id>.json`
   (`failure_kind`, `error`).
2. Kinds: `permanent` (e.g. no/invalid API key: fix the environment, resubmit with a new id),
   `timeout` (raise attempt_timeout), `malformed_output` (model ignored the JSON contract),
   `verification_failed` (answer rejected by the verifier; never reported as completed),
   `retryable` (API 429/5xx, retries exhausted).
3. Service-level errors appear as `last error` in status and in service.log. If the loop errors
   20 times in a row the process exits non-zero and the supervisor restarts it.
4. `inbox/rejected/` holds malformed task files with a `.reason` file.
5. A task id already used is not run again; resubmit with a new `--id`.

## 8. Live Gemini run (verified once, 2026-12-01)
    echo 'GEMINI_API_KEY=<your key>' >> PREFIX/orchestrator.env     # file is mode 600
    # config: "model": "auto" (or "gemini"); optional "gemini_model": "gemini-3.1-flash-lite"
    sh PREFIX/stop.sh; sh deploy/install.sh --prefix PREFIX         # restart picks up the env file
    python3 -m orchestrator.status --config PREFIX/config.json      # shows model: gemini
The key is sent in the `x-goog-api-key` header, never in the URL. Free-tier model availability
changes; if a model returns 404 set `gemini_model` to one that works.

## 9. A deployment that stays up, at zero cost

`deploy/install.sh` gives you a supervised service on whatever machine you run it on. What
that machine is decides whether the deployment is permanent:

| where | cost | what it really is | what it needs |
|---|---|---|---|
| a machine that is always on (a home box, a spare PC, a phone-hosted Linux) | $0 | a real daemon, restarts on crash, resumes from SQLite | that machine stays on |
| the Codespace already in use | $0 inside the monthly free hours | a daemon while the Codespace is awake; it sleeps when idle | nothing new |
| GitHub Actions on a schedule, `exit_when_idle: true` | $0 inside the private-repo minutes | a queue drainer that runs for a few minutes per schedule, not a daemon | state carried between runs (artifact or committed data dir), which is the open design question |
| a free-tier VM (Oracle Always Free, GCP e2-micro) | $0 | a real daemon | a new account and card verification, which is the owner's decision |

This sandbox is none of those: it restarts, and anything started here stops with it. A
service started here proves the deployment works, not that it is permanent.
