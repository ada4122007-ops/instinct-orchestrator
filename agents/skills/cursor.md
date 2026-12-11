---
id: cursor
name: Cursor
url: https://cursor.com/
what: an editor with an agent that writes and reviews code inside a repository
use_when: code has to be written or reviewed in a repo, with the repo as context
needs_from_user: the repository, and the change wanted
execution: api
status: needs_key
api: Cursor Background Agents API key
---

Marked `needs_key`. Inside this room the same work has a home already: the
`opencode` agent is the code agent, and it is not connected yet either.

Do not route code work to a text agent and call it done: a patch nobody ran is not a
patch.
