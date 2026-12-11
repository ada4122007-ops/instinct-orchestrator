#!/bin/sh
# One scheduled run of the Telegram room, for a host that is not always on.
#
#   STATE_DIR=/srv/orchestrator/data FRONT_CONFIG=/srv/orchestrator/telegram.json \
#   BUDGET_SECONDS=1500 sh scripts/telegram_room_run.sh
#
# The shape of a run: the service starts, the front polls for BUDGET_SECONDS, the
# service is asked to stop and drains, then the state is checkpointed. Whatever was
# not finished stays in the state directory and is continued by the next run - the
# front's pending list and the queue's own recovery are what make that true.
#
# Telegram holds undelivered messages for 24 hours and the offset is saved, so the
# messages that arrive between two runs are taken by the next one, in order, once.
set -eu

STATE_DIR=${STATE_DIR:?set STATE_DIR to the data directory the runs share}
FRONT_CONFIG=${FRONT_CONFIG:-}
BUDGET_SECONDS=${BUDGET_SECONDS:-1500}
SERVICE_CONFIG=${SERVICE_CONFIG:-}
ROSTER=${ROSTER:-agents/team.json}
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
    "leader": {"enabled": True, "timeout": 30},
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

# The service's config: one worker, the same data directory, draining on request.
if [ -z "$SERVICE_CONFIG" ]; then
  SERVICE_CONFIG="$STATE_DIR/service.json"
  python3 - "$STATE_DIR" <<'PY'
import json, os, sys
state = sys.argv[1]
doc = {"base_dir": os.path.join(state, "data"), "model": "auto", "workers": 1,
       "poll_interval": 0.05, "attempt_timeout": 120, "max_attempts": 3,
       "shutdown_grace": 20, "exit_when_idle": False}
with open(os.path.join(state, "service.json"), "w", encoding="utf-8") as f:
    json.dump(doc, f, indent=2, sort_keys=True)
print("wrote", os.path.join(state, "service.json"))
PY
fi

service_rc=0
python3 -m orchestrator.service "$SERVICE_CONFIG" >>"$LOG" 2>&1 &
SERVICE_PID=$!
echo "service started pid $SERVICE_PID, log $LOG"

cleanup() {
  if kill -0 "$SERVICE_PID" 2>/dev/null; then
    kill -TERM "$SERVICE_PID" 2>/dev/null || true
    wait "$SERVICE_PID" || true
  fi
}
trap cleanup EXIT INT TERM

# The front owns the run's clock: it polls until the budget is spent, then exits.
front_rc=0
python3 -m orchestrator.telegram --config "$FRONT_CONFIG" \
    --budget-seconds "$BUDGET_SECONDS" >>"$LOG" 2>&1 || front_rc=$?
echo "front exited rc=$front_rc after ${BUDGET_SECONDS}s"

cleanup
trap - EXIT INT TERM

# Fold the write-ahead log in and verify the database before anyone saves it.
python3 -m orchestrator.actions_run checkpoint --state "$STATE_DIR" || true

echo "--- tail of $LOG ---"
tail -n 25 "$LOG" || true

if [ "$front_rc" != "0" ]; then
  echo "the front exited $front_rc" >&2
  exit "$front_rc"
fi
exit 0
