#!/bin/sh
# One scheduled run of the Telegram room, for a host that is not always on.
#
#   STATE_DIR=/srv/orchestrator/data FRONT_CONFIG=/srv/orchestrator/telegram.json \
#   SESSION_SECONDS=1500 sh scripts/telegram_room_run.sh
#
# The shape of a session: the service starts, the front polls for SESSION_SECONDS, the
# service is asked to stop and drains, then the state is checkpointed. Whatever was
# not finished stays in the state directory and is continued by the next run - the
# front's pending list and the queue's own recovery are what make that true.
#
# Telegram holds undelivered messages for 24 hours and the offset is saved, so the
# messages that arrive between two runs are taken by the next one, in order, once.
set -eu

STATE_DIR=${STATE_DIR:?set STATE_DIR to the data directory the runs share}
FRONT_CONFIG=${FRONT_CONFIG:-}
# A session, not a window: the front polls continuously for this long and the job that
# hosts it has a timeout a little beyond it, so the session always ends on its own terms.
SESSION_SECONDS=${SESSION_SECONDS:-19800}      # 5h30m, under the job's 340-minute timeout
CHECKPOINT_EVERY=${CHECKPOINT_EVERY:-300}      # a state checkpoint every 5 minutes
CHECKPOINT_CMD=${CHECKPOINT_CMD:-}             # scripts/telegram_room_checkpoint.sh
SERVICE_CONFIG=${SERVICE_CONFIG:-}
ROSTER=${ROSTER:-agents/team.json}
# One JSON line per provider attempt, kept next to the state: which model answered,
# how long it took, and how the ones that did not answer ended. Also on stderr, so it
# shows up in the job log without opening the state.
MODEL_USAGE_LOG=${MODEL_USAGE_LOG:-$STATE_DIR/model_usage.jsonl}
export MODEL_USAGE_LOG
TG_ALLOWED_CHATS=${TG_ALLOWED_CHATS:?set TG_ALLOWED_CHATS to the room id(s), comma separated}
TG_ALLOWED_USERS=${TG_ALLOWED_USERS:-}
TG_TOKEN_ENV=${TG_TOKEN_ENV:-TELEGRAM_ROOM_BOT_TOKEN}
LOG=${LOG:-$STATE_DIR/room.log}

mkdir -p "$STATE_DIR"

# The front's config, written from the environment so no secret is ever a file in git.
if [ -z "$FRONT_CONFIG" ]; then
  FRONT_CONFIG="$STATE_DIR/telegram.json"
  python3 - "$STATE_DIR" "$ROSTER" "$TG_ALLOWED_CHATS" "$TG_ALLOWED_USERS" "$TG_TOKEN_ENV" <<'PY'
import json, os, sys
state, roster, chats, users, token_env = sys.argv[1:6]
doc = {
    "base_dir": os.path.join(state, "data"),
    "queue": "inbox",
    "token_env": token_env,
    "token_file": None,
    "allowed_chats": [int(c) for c in chats.replace(" ", "").split(",") if c],
    "allowed_users": [int(u) for u in users.replace(" ", "").split(",") if u],
    # The owner's own room: a message he writes there is for the room, not something
    # to be ignored because it did not name the bot. allowed_users is what keeps
    # strangers out, not this flag.
    "addressed_only": os.environ.get("TG_ADDRESSED_ONLY", "0") == "1",
    "roster": os.path.abspath(roster),
    "state_file": os.path.join(state, "telegram-state.json"),
    "poll_timeout": 25,
    "max_pending": 20,
    "task_timeout": 3600,
    "stall_notice": 120,
    "send_interval": 1.0,
    "default_agent": os.environ.get("TG_DEFAULT_AGENT") or "gemini",
    # An agent's own bot answers every DM itself: no leader, no @, one agent per chat.
    # TG_ROOMS is the JSON list of solo rooms; empty means the old team room.
    "rooms": json.loads(os.environ.get("TG_ROOMS") or "[]"),
    # TG_AGENT_BOTS: handle -> that agent's own bot username, so a leader bot can
    # hand work over with one @mention in the shared group.
    "agent_bots": json.loads(os.environ.get("TG_AGENT_BOTS") or "{}"),
    "leader": {"enabled": os.environ.get("TG_LEADER", "1") == "1", "timeout": 30},
    "redact_env": [token_env, "GEMINI_API_KEY", "GROQ_API_KEY", "OPENROUTER_API_KEY"],
    "log_file": os.path.join(state, "telegram.log"),
    "token_guard": {"enabled": True, "reserved_env": ["TELEGRAM_BOT_TOKEN",
                                                      "TELEGRAM_BRIDGE_TOKEN"],
                    "reserved_files": [], "lock_dir": state},
}
with open(os.path.join(state, "telegram.json"), "w", encoding="utf-8") as f:
    json.dump(doc, f, indent=2, sort_keys=True)
print("wrote", os.path.join(state, "telegram.json"))
PY
fi

# Who is this bot: one read-only getMe. It prints the username and id only, never the
# token, and it is the first thing to look at when a room refuses to answer.
python3 -m orchestrator.telegram --config "$FRONT_CONFIG" --check 2>&1 | head -3 || true

# The service's config: one worker, the same data directory, draining on request.
if [ -z "$SERVICE_CONFIG" ]; then
  SERVICE_CONFIG="$STATE_DIR/service.json"
  python3 - "$STATE_DIR" <<'PY'
import json, os, shutil, sys
state = sys.argv[1]
doc = {"base_dir": os.path.join(state, "data"), "model": "auto", "workers": 1,
       "poll_interval": 0.05, "attempt_timeout": 120, "max_attempts": 3,
       "shutdown_grace": 20, "exit_when_idle": False}
# opencode runs as a CLI worker on the same checkout, with the model key the room
# already has. Only registered when the binary is on PATH, so a session without it
# says "no worker for opencode" instead of queueing work that cannot run.
# Two capabilities with no bot of their own, served by a worker on the same keys:
# chatgpt by an open OpenAI model on Cloudflare, manus by the read-only web agent.
MODEL_ENV = ["PATH", "HOME", "TMPDIR", "GEMINI_API_KEY", "GEMINI_MODELS",
             "EXTRA_PROVIDERS", "CLOUDFLARE_BASE_URL", "CLOUDFLARE_API_KEY",
             "CLOUDFLARE_MODELS", "OPENROUTER_API_KEY", "OPENROUTER_MODELS",
             "MODEL_USAGE_LOG"]
doc.setdefault("extra_workers", []).append({
    "id": "chatgpt", "capabilities": ["chatgpt"],
    "command": ["python3", "examples/cli_worker.py", "--",
                "python3", "scripts/model_task.py",
                "cloudflare/@cf/openai/gpt-oss-120b", "{prompt}"],
    "env_allow": MODEL_ENV, "timeout": 300,
})
doc["extra_workers"].append({
    "id": "manus", "capabilities": ["manus"],
    "command": ["python3", "examples/cli_worker.py", "--",
                "python3", "scripts/web_task.py", "{prompt}"],
    "env_allow": MODEL_ENV, "timeout": 600,
})
if shutil.which("opencode"):
    doc.setdefault("extra_workers", []).append({
        "id": "opencode", "capabilities": ["opencode"],
        "command": ["python3", "examples/cli_worker.py", "--",
                    "sh", "scripts/opencode_task.sh", "{prompt}"],
        "env_allow": ["PATH", "HOME", "TMPDIR", "GEMINI_API_KEY", "OPENROUTER_API_KEY"],
        "timeout": 600,
    })
with open(os.path.join(state, "service.json"), "w", encoding="utf-8") as f:
    json.dump(doc, f, indent=2, sort_keys=True)
print("wrote", os.path.join(state, "service.json"))
PY
fi

service_rc=0
python3 -m orchestrator.service "$SERVICE_CONFIG" >>"$LOG" 2>&1 &
SERVICE_PID=$!
echo "service started pid $SERVICE_PID, log $LOG"

front_pid=""
cp_pid=""
interrupted=0

stop_service() {
  if [ -n "$SERVICE_PID" ] && kill -0 "$SERVICE_PID" 2>/dev/null; then
    kill -TERM "$SERVICE_PID" 2>/dev/null || true
    wait "$SERVICE_PID" 2>/dev/null || true
  fi
}

stop_front() {
  # The front handles SIGTERM itself: it stops polling, saves the offset and the pending
  # list, and exits. Give it that time before taking it down.
  if [ -n "$front_pid" ] && kill -0 "$front_pid" 2>/dev/null; then
    kill -TERM "$front_pid" 2>/dev/null || true
    i=0
    while [ $i -lt 30 ] && kill -0 "$front_pid" 2>/dev/null; do
      sleep 1
      i=$((i + 1))
    done
    kill -KILL "$front_pid" 2>/dev/null || true
  fi
}

on_signal() {
  # A cancelled or timed-out job sends TERM. Stop the poller, then let the normal path
  # below checkpoint and exit 0 - a killed session should not look like a failed one.
  interrupted=1
  echo "signal received: stopping the session cleanly"
  stop_front
}

trap on_signal TERM INT
trap 'stop_service; [ -n "$cp_pid" ] && kill "$cp_pid" 2>/dev/null || true' EXIT

# The front polls continuously for the whole session.
python3 -m orchestrator.telegram --config "$FRONT_CONFIG" \
    --budget-seconds "$SESSION_SECONDS" >>"$LOG" 2>&1 &
front_pid=$!
echo "front started pid $front_pid, session ${SESSION_SECONDS}s"

# A checkpoint every few minutes, so a job that dies takes minutes with it rather than
# the session's offset and pending work.
if [ -n "$CHECKPOINT_CMD" ] && [ "$CHECKPOINT_EVERY" -gt 0 ]; then
  (
    while kill -0 "$front_pid" 2>/dev/null; do
      sleep "$CHECKPOINT_EVERY"
      kill -0 "$front_pid" 2>/dev/null || break
      sh -c "$CHECKPOINT_CMD" >>"$LOG" 2>&1 || echo "periodic checkpoint failed" >>"$LOG"
    done
  ) &
  cp_pid=$!
fi

front_rc=0
wait "$front_pid" || front_rc=$?
[ "$interrupted" = "1" ] && front_rc=0
echo "front exited rc=$front_rc"

stop_front
stop_service
[ -n "$cp_pid" ] && kill "$cp_pid" 2>/dev/null || true
trap - EXIT INT TERM

# Fold the write-ahead log in and verify the database before anyone saves it.
python3 -m orchestrator.actions_run checkpoint --state "$STATE_DIR" || true

# The last checkpoint of the session: the state the next one restores.
if [ -n "$CHECKPOINT_CMD" ]; then
  FINAL=1 sh -c "$CHECKPOINT_CMD" >>"$LOG" 2>&1 || echo "final checkpoint failed" >&2
fi

# The job log of a public repository is public: the room's words stay in the state
# directory, which travels sealed, and only the routing facts are printed here.
# telegram.log is the front's structured log - one JSON event per line.
here=$(dirname "$0")
echo "--- last events (no message text) ---"
tail -n 200 "$STATE_DIR/telegram.log" 2>/dev/null | python3 "$here/telegram_room_log_summary.py" 25 || true

exit "$front_rc"
