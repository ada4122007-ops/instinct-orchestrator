#!/bin/sh
# One checkpoint: seal the room's state directory and put it on the state branch as a
# single commit. Used twice - every few minutes inside a long session, and once at the
# end of it - so that a job that is killed loses minutes rather than a whole session.
#
#   STATE_DIR=... STATE_BRANCH=... TG_STATE_KEY=... sh scripts/telegram_room_checkpoint.sh
#   FINAL=1 ... sh scripts/telegram_room_checkpoint.sh     # after the service stopped
#
# The seal is a copy: the front keeps writing to its own directory while this runs, and a
# snapshot taken mid-write is still a valid sqlite file plus its WAL.
set -eu

STATE_DIR=${STATE_DIR:?set STATE_DIR}
STATE_BRANCH=${STATE_BRANCH:?set STATE_BRANCH}
KEY=${TG_STATE_KEY:-}
FINAL=${FINAL:-0}
CRYPTO=${CRYPTO:-scripts/telegram_state_crypto.sh}

if [ -z "$KEY" ]; then
  echo "error: TG_STATE_KEY is not set: the state branch is public and holds ciphertext or nothing" >&2
  exit 2
fi
if [ ${#KEY} -lt 32 ]; then
  echo "error: TG_STATE_KEY is shorter than 32 characters" >&2
  exit 2
fi
[ -d "$STATE_DIR" ] || { echo "error: no state directory at $STATE_DIR" >&2; exit 2; }
[ -f "$CRYPTO" ] || { echo "error: cannot find $CRYPTO" >&2; exit 2; }

if [ "$FINAL" = "1" ]; then
  # The service is stopped: fold the write-ahead log in and check the database before
  # it becomes the state everyone restores from.
  python3 -m orchestrator.actions_run checkpoint --state "$STATE_DIR" >/dev/null 2>&1 || true
fi

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT INT TERM
mkdir -p "$work/stage"
# A copy, so a live front writing to its directory cannot be sealed half-written.
tar cf - -C "$STATE_DIR" \
    --exclude='*.lock' --exclude='*.tmp-*' --exclude='room.log' \
    --exclude='telegram.log' --exclude='service.log' . 2>/dev/null | tar xf - -C "$work/stage"

sh "$CRYPTO" seal "$work/stage" "$work/state.tar.gz.enc" >/dev/null

export GIT_INDEX_FILE="$work/index"
export GIT_AUTHOR_NAME="orchestrator-bot"
export GIT_AUTHOR_EMAIL="orchestrator-bot@users.noreply.github.com"
export GIT_COMMITTER_NAME="$GIT_AUTHOR_NAME"
export GIT_COMMITTER_EMAIL="$GIT_AUTHOR_EMAIL"
git --work-tree="$work" add state.tar.gz.enc state.tar.gz.enc.hmac
tree=$(git write-tree)
stamp=$(date -u '+%Y-%m-%dT%H:%M:%SZ')
commit=$(git commit-tree "$tree" -m "room state: ${stamp} (run ${GITHUB_RUN_ID:-local})")
git push --force -q origin "$commit:refs/heads/$STATE_BRANCH"
echo "checkpoint $commit on $STATE_BRANCH at $stamp"
