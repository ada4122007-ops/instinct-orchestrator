#!/bin/sh
# Migrate the service's state branch from plaintext to a sealed snapshot.
#
#   REPO=/path/to/clone ORCH_STATE_KEY=... sh scripts/orch_state_migrate.sh
#   DRY_RUN=1 ... sh scripts/orch_state_migrate.sh        # everything but the push
#
# What it does, in this order, and it refuses to go on if any step disagrees:
#
#   1. read the branch as it is today (plaintext: data/, results, the database),
#   2. seal it with ORCH_STATE_KEY (same script the room uses),
#   3. open the sealed file into a second directory and compare it with the original,
#      file by file, content by content - a migration is only worth anything if the
#      copy it replaces really is the same data,
#   4. only then build a commit whose tree is the two sealed files and nothing else,
#      and force-push it over the branch.
#
# The plaintext is gone from the branch's tip after step 4, but it is still in the
# branch's history (and in any clone). Rotating to a new branch name, or rewriting
# history, is a separate decision; this script only stops the leak going forward.
#
# Same rule as everywhere else here: no key, no run.
set -eu

REPO=${REPO:-.}
BRANCH=${BRANCH:-orchestrator-state}
KEY=${ORCH_STATE_KEY:-}
DRY_RUN=${DRY_RUN:-0}
CRYPTO=${CRYPTO:-scripts/telegram_state_crypto.sh}

die() { echo "error: $*" >&2; exit 2; }

if [ -z "$KEY" ]; then
  die "ORCH_STATE_KEY is not set: refusing to migrate a state branch without a key"
fi
if [ ${#KEY} -lt 32 ]; then
  die "ORCH_STATE_KEY is shorter than 32 characters: generate one with 'openssl rand -base64 32'"
fi
[ -f "$CRYPTO" ] || die "cannot find $CRYPTO"
[ -d "$REPO/.git" ] || die "$REPO is not a git clone"

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT INT TERM
mkdir -p "$work/plain" "$work/sealed" "$work/check"

echo "1. reading $BRANCH from $REPO"
git -C "$REPO" fetch --depth 1 origin "refs/heads/$BRANCH:refs/remotes/origin/$BRANCH" \
  || die "cannot fetch $BRANCH"
git -C "$REPO" archive "origin/$BRANCH" | tar -x -C "$work/plain"
files=$(find "$work/plain" -type f | wc -l | tr -d ' ')
echo "   $files file(s), $(du -sh "$work/plain" | cut -f1)"

if [ -f "$work/plain/state.tar.gz.enc" ]; then
  echo "   already sealed: nothing to migrate"
  exit 0
fi

echo "2. sealing"
TG_STATE_KEY="$KEY" sh "$CRYPTO" seal "$work/plain" "$work/sealed/state.tar.gz.enc"

echo "3. verifying the sealed copy against the original"
TG_STATE_KEY="$KEY" sh "$CRYPTO" open "$work/sealed/state.tar.gz.enc" "$work/check"
# The seal leaves out logs, locks and token files on purpose, so those are the only
# differences that are allowed to show up.
diff -r "$work/plain" "$work/check" > "$work/diff.txt" 2>&1 || true
problems=$(grep -v -E "Only in $work/plain(: | .*\.(log|lock|token|tmp-[^ ]*)$)" "$work/diff.txt" || true)
if [ -n "$problems" ]; then
  echo "$problems" >&2
  die "the sealed copy does not match the original; nothing was pushed"
fi
echo "   identical ($(cat "$work/sealed/state.tar.gz.enc" | wc -c | tr -d ' ') bytes sealed)"

if [ "$DRY_RUN" = "1" ]; then
  echo "4. dry run: would force-push one commit with $(ls "$work/sealed" | tr '\n' ' ')to $BRANCH"
  exit 0
fi

echo "4. replacing the branch tip"
export GIT_INDEX_FILE="$work/index"
export GIT_AUTHOR_NAME="orchestrator-bot"
export GIT_AUTHOR_EMAIL="orchestrator-bot@users.noreply.github.com"
export GIT_COMMITTER_NAME="$GIT_AUTHOR_NAME"
export GIT_COMMITTER_EMAIL="$GIT_AUTHOR_EMAIL"
git -C "$REPO" --work-tree="$work/sealed" add -A
tree=$(git -C "$REPO" write-tree)
stamp=$(date -u '+%Y-%m-%dT%H:%M:%SZ')
commit=$(git -C "$REPO" commit-tree "$tree" -m "state: sealed snapshot (${stamp}); plaintext removed from the tip")
git -C "$REPO" push --force origin "$commit:refs/heads/$BRANCH"
echo "pushed $commit to $BRANCH: the tip now holds only the sealed snapshot"
