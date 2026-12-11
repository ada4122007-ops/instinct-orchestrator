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

Not verified yet: a real coding task through the room. The worker registration and
the roster flag are in place; the first run that sees a finished opencode task is
what turns this line into evidence.
