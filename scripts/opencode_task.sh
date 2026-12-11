#!/bin/sh
# One opencode task, on its own branch, never on main.
#
# The owner's rule: the room may change code and open branches by itself; merging to
# main waits for his yes. So this script creates a branch, lets opencode work in it,
# commits what changed, pushes that branch, and stops there. There is no merge step
# here on purpose - nothing in this file can put anything on main.
#
# Usage: opencode_task.sh "<the task>"
set -eu

prompt=${1:-}
if [ -z "$prompt" ]; then
    echo "opencode_task: empty task" >&2
    exit 2
fi

branch="agent/opencode-$(date -u +%Y%m%d-%H%M%S)"
git checkout -q -b "$branch"
echo "branch: $branch"

# opencode reads GEMINI_API_KEY (or another provider key) from the environment.
set +e
opencode run "$prompt"
rc=$?
set -e

if [ -n "$(git status --porcelain)" ]; then
    git add -A
    git -c user.email=agent@instinct -c user.name="instinct opencode" \
        commit -q -m "opencode: $(printf '%s' "$prompt" | head -c 120)"
    git push -q origin "$branch" || echo "opencode_task: push failed for $branch" >&2
    echo "changed: $(git diff --stat HEAD~1 HEAD 2>/dev/null | tail -1)"
else
    echo "changed: nothing"
fi

echo "opencode exit: $rc"
exit 0
