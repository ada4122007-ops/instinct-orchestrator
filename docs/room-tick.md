# room-tick: the outside clock for the room

GitHub never delivered a `schedule` tick for `telegram-room.yml` - zero runs with
`event=schedule`, while manual dispatches work every time. So the clock moved
outside: a Cloudflare Worker with a Cron Trigger asks GitHub to start a session.

## What exists

| piece | where | value |
| --- | --- | --- |
| Worker | Cloudflare, account `97f421e50dda65a981dde4fe150edb6e` | `room-tick` |
| Cron Trigger | that Worker | `*/5 * * * *` |
| Secret | that Worker | `GH_TOKEN` - a fine-grained PAT with `Actions: write` on this repository only |
| Session length | passed by the Worker | `session_seconds=300` (5 minutes) |
| Overlap guard | `telegram-room.yml` | `concurrency: group: telegram-room`, `cancel-in-progress: false` |

The Worker's whole job is one POST:

```
POST https://api.github.com/repos/ada4122007-ops/instinct-orchestrator/actions/workflows/telegram-room.yml/dispatches
{"ref":"main","inputs":{"session_seconds":"300"}}
```

It reads the token from `env.GH_TOKEN` and logs only the response status.

## The five-minute session

Five minutes of polling per tick means the room is alive almost continuously,
with a short gap between sessions. The state checkpoint inside the session
(`CHECKPOINT_EVERY=300`) means a killed job costs minutes, not the session.

## Steps to finish or redo this from scratch

1. Sign in to Cloudflare (the owner's account; no new signup, no card).
2. Deploy the script (API, with an account API token that has Workers Scripts:Edit):
   `PUT /accounts/<acct>/workers/scripts/room-tick` with `metadata={"main_module":"worker.js"}`.
3. Set the clock: `PUT /accounts/<acct>/workers/scripts/room-tick/schedules` with
   `[{"cron":"*/5 * * * *"}]` (the body is a bare array, not an object).
4. Store the GitHub PAT as the Worker secret `GH_TOKEN` - dashboard, Worker
   Settings, Runtime variables and secrets, Key `GH_TOKEN`, Value the PAT, Secret
   ticked, then "Add variable and deploy". Fill the value from the vault, never by
   typing it into a message.
5. Prove it: the next tick starts a run with `event=workflow_dispatch`. Check with
   `gh run list --workflow=telegram-room.yml`; the log line `dispatch 204` in the
   Worker means GitHub accepted it.

## If the token leaks

Delete the Worker secret, create a fresh PAT with the same single permission, and
repeat step 4. The Worker needs nothing else.
