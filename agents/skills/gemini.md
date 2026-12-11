---
id: gemini
name: Gemini
url: https://gemini.google.com/
what: the room's own model: reading, explaining, analysis, long documents, and images
use_when: a task needs a model to read, explain, summarise or write - study material, a long PDF, an answer in Arabic or English
needs_from_user: the material itself, and the shape of the answer wanted
execution: api
status: ready
api: Google AI Studio key (already in this repository as GEMINI_API_KEY)
---

This is the room's default brain, not a side tool: every text agent runs on it.
It is the only skill here whose status is `ready`.

When a task is really "read this and explain it", the leader dispatches to the text
agents and the work stays inside the room. Reach for another tool only when the
deliverable is an image, a deck, a voice or a live search.
