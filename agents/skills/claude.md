---
id: claude
name: Claude
url: https://claude.ai/
what: long-context writing, careful analysis and code review
use_when: the deliverable is a long document or a code review where precision matters more than speed
needs_from_user: the text or the repository, the audience, and the shape of the output
execution: api
status: needs_key
api: Anthropic API key
---

Marked `needs_key`: there is no Anthropic key in this room yet, and nothing here
signs up for one. Until the owner adds it, the same task goes to the room's own model
and the reply says so in one line if the difference matters.

Claude is the right answer for a 40-page document that has to be read whole, or for a
review that must not miss a case.

Checked through OpenRouter on 2026-12-11: the key is valid and lists
`anthropic/claude-haiku-5.5`, but every call returns **402 insufficient credits** -
the account has never purchased credits. So the status stays `needs_key`:
OpenRouter is not a free path to Claude.
