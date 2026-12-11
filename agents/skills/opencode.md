---
id: opencode
name: opencode
url: https://opencode.ai
what: an open-source coding agent that reads and edits a repository from the terminal
use_when: a task is a code change in this repository - a fix, a test, a small feature
needs_from_user: nothing beyond the policy decision on how far it may go (branch only, or merge)
execution: cli
status: ready
api: the opencode CLI, installed in the session by `curl -fsSL https://opencode.ai/install | bash`, driven through examples/cli_worker.py on the room's own model key
---

How it runs: the room's service config registers an `opencode` worker when the
binary is on PATH, running `opencode run "{prompt}"` in the checkout through
`examples/cli_worker.py` (the operator's template, never a program named by the
payload). Without the binary the capability is simply unserved and the room says so.

Cost: zero. opencode is open source and the model key is the one the room already
has (GEMINI_API_KEY, or the OpenRouter/Cloudflare chain).

Policy (the owner's, 2026-12-11): the room may change code and open branches by
itself; merging to main waits for his yes. `scripts/opencode_task.sh` enforces it
structurally - it creates `agent/opencode-<utc>`, runs opencode there, commits,
pushes that branch, and has no merge step at all. The task result names the branch
so the owner can review it. `tests/test_opencode_task.py` runs the script against a
real git repository with a fake opencode binary: the work lands on a branch, main
does not move, and the script contains no way to push to main.
