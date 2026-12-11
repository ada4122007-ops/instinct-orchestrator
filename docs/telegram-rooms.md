# One room per agent (forum topics)

The owner wants to talk to each agent on its own, with one bot for the whole team.
A Telegram forum gives that: every topic has its own `message_thread_id`, and a
message carries it, so the front can send each topic to one agent and put the
answer back where it was asked.

## The rule

Routing key is `(chat_id, thread_id)`. A room listed in `rooms` belongs to one
agent: every message there is that agent's task, with no `@` and no leader. A
message in a topic that is not listed still needs an `@`, exactly as before. The
team room is not listed at all, so it keeps its leader and its behaviour - that is
what makes the migration safe: adding rooms changes nothing that already works.

## Config

```json
"rooms": [
  {"chat_id": -1005706228906, "thread_id": 11, "agent": "gemini"},
  {"chat_id": -1005706228906, "thread_id": 22, "agent": "perplexity",
   "allowed_users": [6614222533]}
]
```

- `thread_id` left out: the whole chat belongs to that agent.
- A specific topic wins over a whole-chat room.
- `allowed_users` limits who may give that agent work; empty means the front's
  own `allowed_users`.
- Commands (`/agents`, `/result`, `/cancel`, `/help`) still work inside an
  agent's topic.

## Shared context (the owner's rule, 2026-12-11)

The room exists to share: routing decides **who answers**, never **who sees**. Every
agent's task prompt carries a `ROOM CONTEXT` block with the last `context_messages`
messages from the whole room (default 15, `0` switches it off), each labelled with
the topic it came from. So an agent working in one topic knows what was asked and
answered in another.

- The answer still goes back to the same `thread_id` the task came from; the pending
  entry stores it, so a restart does not lose the topic.
- Each room's tasks are separate entries in the queue with the room's key, so one
  agent's task never answers in another agent's topic.
- Effects (payments, email, publishing, booking) still stop for the owner's yes in
  the room that asked.

## What the owner does once

1. Turn the team group into a forum (Settings > Topics). This is one-way and old
   messages become an archive; a fresh group is the alternative.
2. Create one topic per agent, named after the agent.
3. Add the bot as an administrator, so it can see every topic.
4. Write one message in each topic. The front reads the topic ids from those
   messages, and the `rooms` entries are filled in from them.

## Tests

`tests/test_telegram_rooms.py` holds the behaviour: a topic message reaches its
agent with no mention; the answer returns to the same topic; two topics are two
agents and their answers never mix; an unlisted topic still needs an `@`; a
whole-chat room answers any topic; a specific topic wins over the whole chat;
commands still work; the team room is unchanged; `allowed_users` on a room is
enforced; and `SharedContextTests` proves the shared context - an agent in one
topic sees a message written in another, each line says which topic it came from,
the block can be switched off, and the team room shares it too.
