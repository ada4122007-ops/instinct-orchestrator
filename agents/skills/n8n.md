---
id: n8n
name: n8n
url: https://n8n.io/
what: self-hosted automation: triggers and steps that run recurring work
use_when: a repeated task should run on its own on a schedule, with the steps visible and editable
needs_from_user: the trigger, the steps, and a place to run it
execution: api
status: needs_connection
api: self-hosted instance and its API key
---

Marked `needs_connection`: it needs his own instance, which is a hosting decision,
not a key.

Inside this room, scheduling already exists: the front runs on a session and the
orchestrator runs on a cron. Reach for n8n when the workflow must talk to other apps.
