# The Telegram room

Status: **built and tested offline on 2026-12-11**. Not connected to a live bot yet: it
needs a bot of its own (not the group bridge's) and the room's chat id, which only the
owner can supply (see "To switch it on"). Everything below has been run, and the run is recorded in
`docs/internal/TELEGRAM_FRONT_DEMO.txt`.

## What it is

The interface is a Telegram room, not a dashboard. The owner writes in the room; the
work is queued, run and verified by the orchestrator that already exists; the answer
comes back to the message that asked for it.

    owner ──@gemini لخص المحاضرة──▶ room ──▶ inbox/<id>.json ──▶ service ──▶ results/<id>.json
      ▲                                                                          │
      └──────────────── 🤖 Gemini · ✅ اتحقق (schema) · الملخص ◀──────────────────┘

Three things make it a room rather than a chat box:

* **a leader** takes every unaddressed message, decides whether it is a question it can
  answer or work for somebody, and names the agent;
* **specialist agents** are addressed with `@handle` and each has a soul file that says
  who it is, what it may do alone and what it must ask about;
* **a verifier** decides when a task is done. The room never reports "تم" for work that
  no verifier accepted, and never invents an answer for a failed task.

## What a message means

| the message | what happens |
| --- | --- |
| `@gemini لخص المحاضرة` | one task for gemini, ack, then its verified answer |
| `@gemini ... @perplexity ...` | one task per mentioned agent (fan-out) |
| `/task @gemini ...` | same as a mention, without the leader's judgement |
| `@<the room's bot> إيه أخبار الطابور؟` | the leader answers, or dispatches |
| a reply to the bot | the leader, without needing a mention |
| anything unaddressed in a group | **ignored**: it is somebody else's conversation |
| anything in a private chat | the leader (set `addressed_only: false`) |
| `/agents` `/status` `/result <id>` `/cancel <id>` `/id` `/help` | the front answers |
| `نعم` / `تمام` / `yes` | approves the staged action |
| `لا` / `بلاش` / `no` | drops it, and says nothing was executed |
| a message from a bot | ignored, always: a bot that answers a bot is a loop |

Every agent gets its soul file prepended to the task, so the agent's standing rules are
part of the task file on disk, not a hidden part of the front.

## One bot token, one poller

`getUpdates` has one reader. Two processes polling the same token take updates from each
other, and whichever saves the offset first makes the other lose messages - silently,
because both look alive. The group bridge already polls its bot, so the room must have its
own bot, and the front refuses to start on a token that is already in use
(`orchestrator/telegram/guard.py`):

| check | what it catches |
| --- | --- |
| `token_guard.reserved_env` | the room's token is the same value as a variable another process polls with (name it, e.g. `TELEGRAM_BOT_TOKEN`) |
| `token_guard.reserved_files` | the same value as the token in another process's token file |
| the host lock, `orchestrator-telegram-<fingerprint>.lock` | a second front on this host, by pid. A lock left by a dead pid is taken over, so a kill needs no clean-up |
| the `token` field in the state file | a front started with a different token inheriting another room's offset |

The fingerprint is `sha256(token)[:16]`: it is safe to log and to put in a file name, and
it is never the token. Exit codes are distinct on purpose: `2` bad config, `3` token
already in use, `4` token rejected by Telegram. The guard cannot see another machine, so
the room's own bot is the real answer; the checks are what make a mistake loud on one host.

## Choosing a tool

The room knows twenty outside tools - image, deck, voice, research, notes, automation -
as skill files in `agents/skills/`, one per tool. The leader reads a one-line index of
all of them and picks by the task; a tool that is not connected is named as such in the
reply instead of being pretended. See `docs/telegram-skills.md`.

## Running it for free: a scheduled session

There is no paid host and no card. The free path that is already proven in this project is
GitHub Actions (`.github/workflows/orchestrator-scheduled.yml` runs the service that way),
so the room uses the same shape: `scripts/telegram_room_run.sh` plus
`.github/workflows/telegram-room.yml`.

    cron "0 */6 * * *"       one session every six hours, polling for 5h30m of it
    who may talk             allowed_chats: the room and the owner's private chat (a private
                             chat id is the person's user id); allowed_users: the owner
    state                    branch telegram-state: data/ (db, inbox, results) and telegram-state.json
    overlap                  concurrency group telegram-room; a second run waits, and only the
                             newest waiting run is kept, so a tick with nowhere to go is dropped
    checkpoint               every 5 minutes from inside the session, plus one at the end

A short window on a tight cron was the first shape and it did not hold: GitHub delivers a
scheduled tick minutes late - often more than the tick interval itself - so a two-minute
window answers late, and a brand-new workflow's schedule may not fire at all. One long
session removes the tick from the path of an answer: the front polls continuously for
`SESSION_SECONDS` (5h30m), the job's timeout is ten minutes longer so the session always
ends on its own clock, and a checkpoint script seals and force-pushes the state every five
minutes while it runs. A killed job therefore loses minutes, not the session.

What a session does: restore state, start the service, poll continuously, stop the service
and let it drain, fold the write-ahead log, checkpoint the database, seal and push the
state, and print the front's recent events. The offset lives in the state file, so a
message is never answered twice.

The limits, stated plainly:

* **Inside a session the room answers in seconds.** Between sessions it is quiet.
* **The gap between sessions is 30 minutes on paper.** A 5h30m session in a six-hour slot
  leaves half an hour; a late tick adds its lateness to that, and a tick that never fires
  leaves the room quiet until the next one or a manual dispatch.
* **Messages that arrive between sessions are not lost.** Telegram holds undelivered
  updates for 24 hours, and the offset is saved, so the next session takes them in order, once.
* **A task that does not finish inside its session** stays in the state branch; the next
  session's service continues it and the front posts the result then.
* **A cancelled job is killed, not drained.** GitHub sends the cancellation and then takes
  the process tree down; the periodic checkpoint is what keeps that cheap (at most five
  minutes of state), and the artifact of that run is not uploaded.
* **The job log is public.** The workflow runs in a public repository, so the room's words
  never reach stdout: only `event`, `chat_id` and `message_id` are printed, which is enough
  to confirm that a reply went out and which message it was.
* **Free minutes are per repository visibility.** A public repository's standard runners
  are free, so a five-hour job costs nothing and does not compete with the hourly service.
* **Scheduled workflows are disabled after 60 days without repository activity.** A commit
  or a manual dispatch re-enables them; a room nobody uses goes quiet rather than failing.
* **The state branch is a snapshot, force-pushed once per checkpoint**, the same convention
  as the service's own scheduled deployment, so it does not grow a commit per message.

**The snapshot is sealed before it lands on a branch.** The workflow runs in this public
repository, so a branch is free - and readable by anyone. The room's state holds the
owner's own messages and the agents' answers, so it is never written there in plaintext:

    state.tar.gz.enc        AES-256-CBC, PBKDF2 (300k iterations), random salt
    state.tar.gz.enc.hmac   HMAC-SHA256 over the ciphertext, checked before decryption

`scripts/telegram_state_crypto.sh` does both directions (encrypt-then-MAC, because
openssl's `enc` has no AEAD mode). The key is the `TG_STATE_KEY` secret
(`openssl rand -base64 32`), read from the environment so it never appears in `ps`. Three
hard rules, all enforced in the workflow and the script:

* no key, or a key shorter than 32 characters, fails the run **before** anything is
  written - a snapshot is never sealed with an empty key and never left plaintext;
* a branch that exists without a sealed snapshot is refused, not guessed at, and nothing
  is overwritten;
* logs and lock files are excluded from the archive, so a log never rides along.

The branch therefore contains two files and nothing else: ciphertext, and the MAC that
proves the key is right. What is inside is unreadable without the secret.

What the workflow needs set (Settings > Secrets and variables > Actions):

| name | kind | what it is |
| --- | --- | --- |
| `TELEGRAM_ROOM_BOT_TOKEN` | secret | the room's own bot, from @BotFather |
| `TG_STATE_KEY` | secret | the room's snapshot key: `openssl rand -base64 32` |
| `ORCH_STATE_KEY` | secret | the service's own snapshot key, separate from the room's (DEPLOY.md section 10) |
| `GEMINI_API_KEY` (or `GROQ_API_KEY` / `OPENROUTER_API_KEY`) | secret | the leader's model and the workers |
| `TG_ALLOWED_CHATS` | variable | the room id, e.g. `-1005706228906` |
| `TG_ALLOWED_USERS` | variable | who may command it (the owner's user id) |
| `TG_STATE_REPO` + `TG_STATE_TOKEN` | optional | a private state repository instead, in plaintext by choice |

A private repository for the *workflow* is not an option on the free plan: its 2,000
minutes a month are about 33 hours of coverage, and this pattern needs roughly 1,200
minutes a day to be a chat. Sealing the snapshot is what makes the public branch
acceptable instead.

For a host that stays on, the same code runs as a daemon (`--config ...` with no budget)
under `deploy/telegram.service`, and the free scheduled window is the fallback for when
there is no such host.

## Agents

`agents/team.json` is the roster; `agents/souls/*.md` are the souls. An entry is:

    {"handle": "gemini", "name": "Gemini", "requires": ["llm"],
     "description": "...", "soul": "souls/gemini.md", "aliases": ["جيميناي"]}

`requires` is the queue capability the agent's work needs, and it must match a worker
the service actually runs: `["llm"]` is the built-in model workers, `["chatgpt"]` is the
documented ChatGPT channel (`docs/chatgpt-channel.md`). An agent whose capability has no
worker is `"enabled": false` and the room says `مش متوصل` instead of queueing work nobody
will run. `manus` and `opencode` ship disabled for exactly that reason: the handles exist
so the room can be read, and connecting them is a worker entry, not a code change.

Adding an agent is therefore: a roster entry, a soul file, and a worker that serves its
capability. No front-end code changes.

## Effects: nothing leaves the system without a yes

An agent may not send email, pay, publish or book. If the leader judges that a request
needs one of those, it stages it:

    ⚠️ ده تغيير برّه المنظومة: email على «moaz@example.com»
    المهمة: ابعت الملخص على إيميل معاذ
    أأكّد؟ اكتب «نعم» أو «لا».

Two gates, deliberately:

1. the front submits nothing until the owner answers in the room;
2. the task then carries `"effect": {"kind", "target"}`, and the service refuses it at
   intake unless `effects.authorized` in the service config records that same effect.
   The room reports the refusal with the service's own reason.

## What runs where

| piece | process | state |
| --- | --- | --- |
| `orchestrator.service` | the queue, workers, verification | `data/db`, `data/results` |
| `python -m orchestrator.telegram` | the room: polling, routing, posting | `data/telegram-state.json` |

The front keeps one file: the update offset, the pending tasks, the staged action, and
counters. Every pass writes it atomically, so a kill loses at most one pass and a
redelivered update cannot run the same work twice (the task id is derived from the chat
and the message, and the queue refuses a duplicate id).

It reaches the queue through `queue: "inbox"` (the documented directory protocol, no
token, no port) or `queue: "http"` (the loopback API, which is the only one that can
cancel a task).

## Config

`deploy/telegram.config.sample.json`, validated by `orchestrator/telegram/config.py`:

| key | default | meaning |
| --- | --- | --- |
| `base_dir` | - | the service's data directory (inbox, results) |
| `queue` | `inbox` | `inbox` or `http` |
| `http` | - | `{base_url, token_env|token_file, timeout}` for `queue: "http"` |
| `token_file` | - | the bot token in a 0600 file (preferred) |
| `token_env` | `TELEGRAM_BOT_TOKEN` | or an environment variable; `null` disables the fallback |
| `allowed_chats` | **required** | the rooms the front serves. Empty is refused at load |
| `allowed_users` | `[]` | who may command it. Empty means any human in an allowed room |
| `addressed_only` | `true` | in a group, only a mention or a reply to the bot is work |
| `roster` | **required** | path to `agents/team.json` |
| `state_file` | `<base_dir>/telegram-state.json` | the front's memory |
| `poll_timeout` | `25` | long-poll seconds (Telegram allows 1-50) |
| `max_pending` | `20` | above this, new work is refused with a message, not lost |
| `task_timeout` | `3600` | after this, the room closes the task with a notice |
| `stall_notice` | `120` | one "still running" line, once |
| `send_interval` | `1.0` | minimum seconds between messages to one chat |
| `default_agent` | first enabled | where a leader without a model sends work |
| `leader` | `{enabled: true, timeout: 30}` | the routing model; off means deterministic |
| `redact_env` | `[]` | environment variables whose values are scrubbed from outgoing text |
| `token_guard` | `{enabled: true, reserved_env: [], reserved_files: [], lock_dir: "/tmp"}` | refuses a token another process already polls with |
| `log_file` | - | JSONL: ids, kinds, errors. No message text, no token |

## To switch it on

1. **A token with one poller.** The room does not care which bot it is, or what it is
   called: it reads the name and the id from the token itself (`getMe`) at startup, so the
   same build serves a fresh bot, a renamed one, or the bot the room already has. What it
   does care about is that **no other process polls this token**: two pollers take each
   other's updates (see "One bot token, one poller"). Reusing the bot the group bridge was
   on is fine once the bridge's old token is dead (renewing a token in @BotFather kills
   the old one, and a bridge left running with it just gets `401`); reusing a token that
   is still being polled somewhere is not. Put the token in a file:

        install -m 600 /dev/null /srv/orchestrator/secrets/telegram.token
        printf '%s\n' '<token>' > /srv/orchestrator/secrets/telegram.token

   Never in `config.json`, never in the environment of a shared shell.

2. **The room's chat id.** If it is not already known, add the bot to the room, send any
   message, and read the id from `getUpdates` once; or set `allowed_chats` to the id of
   the room the bot already serves (`-1005706228906` for «A I Agents»). `/id` in the room
   prints it back, but only once the room is already allowed.

3. **The owner's user id** in `allowed_users`, so a member of the room cannot command the
   bot. `/id` prints it the same way.

4. **Group privacy.** For the bot to see `@mentions` in a group it must have privacy mode
   off (BotFather: `/setprivacy` → Disable), or the mention must be a reply. This is a
   BotFather setting, not a code one.

5. **Run it:**

        cd /srv/orchestrator/app
        python3 -m orchestrator.telegram --config /srv/orchestrator/telegram.json --check
        python3 -m orchestrator.telegram --config /srv/orchestrator/telegram.json

   `--check` calls `getMe` and prints the bot's username: it proves the token without
   sending anything to anybody. `--route "..."` prints how one message would route,
   without touching the queue. `--agents` prints the roster. `deploy/telegram.service` is
   a systemd unit for it.

6. **A model key for the leader** (optional). With `GEMINI_API_KEY` (or `EXTRA_PROVIDERS`)
   in the environment the leader makes one bounded call per message to choose the agent
   and write the task. Without it the leader routes to `default_agent` and says so in the
   room: `🧭 القائد مش قادر يوزّع المهمة (...)`. The work still gets done; the choice is
   just not made by a model.

## What is verified

* `tests/test_telegram_protocol.py` (35) - which message is work, for whom; a bot is
  never obeyed; an email is not a mention; an unaddressed group message is not work.
* `tests/test_telegram_roster.py` (16) - the shipped team loads; duplicate handles,
  claimed aliases, bad handles, a missing leader and empty capabilities are refused.
* `tests/test_telegram_api.py` (23) - the token never appears in an error or a `repr`;
  401/404 is permanent, 429 waits the server's `retry_after`; long answers are split
  under the limit and the reply pointer stays on the first chunk.
* `tests/test_telegram_queue.py` (16) - the documented inbox document; a duplicate id is
  refused before anything is written; a rejected task reports the service's reason.
* `tests/test_telegram_leader.py` (21) - three actions only; an invented agent becomes
  the default; the leader cannot dispatch to itself; a rambling model falls back and
  says so.
* `tests/test_telegram_bridge.py` (45) - the round trip, a redelivered update, another
  room, another user, a disabled agent, a failure reported as a failure, the pending cap,
  the stall notice, the timeout, restart with pending work, and a secret scrubbed from an
  answer before it is sent.
* `tests/test_telegram_config.py` (16) - a config that would answer any room is refused;
  a missing token is refused; paths resolve; the shipped sample loads.
* `tests/test_telegram_guard.py` (17) - the same token named in a reserved variable or
  file is refused; a second poller on the same host is refused by pid; a stale lock is
  taken over; a state file from another token is refused; the CLI exits 3 for it.
* `examples/telegram_offline_demo.py` - the **real** service (mock model) and the real
  inbox, with only Telegram faked: message → task → verified result → answer, plus the
  ignored message and the duplicate delivery. Output in
  `docs/internal/TELEGRAM_FRONT_DEMO.txt`.
* `scripts/telegram_state_crypto.sh` - sealed a state directory containing a marked
  string, found that string zero times in the ciphertext, reopened it byte for byte, and
  refused a wrong key, a missing key and a short key (exit 2 each). Transcript in
  `docs/internal/TELEGRAM_STATE_CRYPTO.txt`.
* `scripts/telegram_room_run.sh` - run end to end with an invalid token on purpose: it
  wrote both configs, started and stopped the service, checkpointed the database, and
  exited `4` with `the bot token was rejected`; the token appeared zero times in the log.

## What is not done

* **No live bot.** Nothing has been sent to Telegram from this code. The front has never
  run against a real token: the room's bot does not exist yet, and the bridge's token is
  off limits by design.
* **The leader has not been exercised against a real model.** Its contract is tested
  against scripted replies; the live call needs a provider key in the environment.
* **`manus` and `opencode` have no worker.** Their handles are in the roster, disabled.
* **No cancel on the inbox door.** `/cancel` explains that it needs `http.enabled`.
* **No attachments.** A file the owner sends is not read; only text and captions route.
* **One room per config line, several lines are allowed**, but there is no per-room
  roster: every allowed room sees the same team.

## Security notes

* Only `allowed_chats` is answered, and only `allowed_users` can command it; both are
  checked before anything else happens.
* A bot's message is never obeyed, so two bots in a room cannot loop.
* Messages are sent as plain text, never with a parse mode: an agent's answer is
  arbitrary text and Markdown would turn a stray `*` into a rejected message.
* The token is read from a 0600 file or the environment and scrubbed from every error,
  every log line and every `repr`.
* Values named in `redact_env` are scrubbed from outgoing text, so a key that reaches an
  answer does not reach the room.
* The state file holds ids and timestamps, never message text or a token.

## The owner's rule: nothing is dispatched for him (2026-12-12)

His words: he talks to the agents himself, and the one he addresses is the one that
answers. No middleman. So, in code:

- A bot in the group answers only when the message mentions its own bot username or
  replies to one of its messages. Not mentioned means silent, and that includes the
  leader: "nobody was named, so the leader speaks" is gone.
- The leader never dispatches. A message it would once have handed to an agent now
  gets an answer that names the agent and says where to send the task
  (`_point_at_agent`). The only task the leader can create is the one the owner wrote
  with an @handle himself.
- A message from one bot never creates work in another bot's room. Bot talk is
  context, not a task.

The tests that hold this: `LeaderGroupTests`, `HandoffTests` and the leader cases in
`tests/test_telegram_bridge.py`.
