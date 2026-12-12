# tg-agents: the bots answer from a Cloudflare Worker

Telegram calls this Worker when a message arrives; the Worker asks the model and sends
the answer on the same call, so a reply takes a second instead of waiting for a GitHub
job to pick the message up.

The rules are the room's rules and they live in `index.js`:

- a bot answers only when the owner addresses it: an `@mention` of its own username, or
  a reply to one of its messages;
- a message from a bot is context, never a task;
- nothing is dispatched to another agent, and nothing can pay, publish or message a
  chat that did not ask.

## What it needs before it can run

1. A Cloudflare API token with **Workers Scripts:Edit** and **Workers AI:Read** on the
   account, saved in the owner's vault as `Cloudflare API token - Workers`.
2. The six bot tokens as Worker secrets: `MANUS_BOT_TOKEN`, `OPENCODE_BOT_TOKEN`,
   `LEADER_BOT_TOKEN`, `GEMINI_BOT_TOKEN`, `PERPLEXITY_BOT_TOKEN`, `CHATGPT_BOT_TOKEN`.
3. One path secret, `WEBHOOK_SECRET`, so the URL Telegram calls is not guessable.

## Deploy

    python3 scripts/build_worker_agents.py            # souls + usernames baked in
    cd workers/telegram-bot
    CLOUDFLARE_API_TOKEN=... npx wrangler deploy
    npx wrangler secret put WEBHOOK_SECRET
    npx wrangler secret put MANUS_BOT_TOKEN           # one per agent

## Move one bot over, then the rest

    sh scripts/set_webhook.sh set manus /path/to/manus-token https://tg-agents.<sub>.workers.dev <secret>
    python3 scripts/bot_webhook_url.py "$(cat /path/to/manus-token)"   # prints the URL

The scheduled poller checks `scripts/bot_webhook_url.py` before it starts and stands
down for a bot that has a webhook, so the two never read one token at the same time.
Taking it back:

    sh scripts/set_webhook.sh del manus /path/to/manus-token
