---
id: grok
name: Grok
url: https://grok.com/
what: xAI's model: very recent information, and image or video generation in the app
use_when: the task needs what happened in the last hours, or a short generated video clip
needs_from_user: the question, or the description of the clip
execution: api
status: needs_key
api: xAI API key
---

Marked `needs_key`. The video generation lives in the app, not the API: a clip the
owner wants produced needs his own account, so the room stages the description and he
runs it.

Checked through OpenRouter on 2026-12-11: `x-ai/grok-4.5` is listed, but the call
returns **402 insufficient credits**. The status stays `needs_key`.

