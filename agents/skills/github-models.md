---
id: github-models
name: GitHub Models
url: https://models.github.ai
what: models served from a GitHub account, no separate provider key
use_when: only after the probe shows a catalog for this account - today it shows nothing
needs_from_user: nothing can be done from here; the account is not served by the endpoint
execution: api
status: needs_owner_action
api: models.github.ai returns 200 with the body "OK" and no catalog, from inside Actions and from outside
---

**When:** an agent wants an LLM without a separate provider key.

**State:** unavailable to this account (2026-12-11). The probe workflow
`.github/workflows/models-probe.yml` runs green on main, but from inside Actions
`GET https://models.github.ai/catalog/models` answers **200 with the body "OK"** -
no JSON catalog, zero models - and the same "OK" comes back for any path and with
no token at all. That endpoint is not serving this account, so there is no model to
call and no free tier to use. The probe stays as a diagnostic: re-run it before
believing any GitHub Models claim.

**Do not** count on GitHub Models as a free provider for the room.
