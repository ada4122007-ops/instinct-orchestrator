# Two capabilities without their own account: chatgpt and manus

The room has five agents. Three of them talk through a bot of their own (gemini,
perplexity, chatgpt) and two run only as workers. This note records what serves the
two capabilities that have no account behind them, and why.

## chatgpt - an open OpenAI model on Cloudflare

`scripts/model_task.py` answers a task with one named model, here
`cloudflare/@cf/openai/gpt-oss-120b` through the Cloudflare AI gateway. The model is
named in the worker's command, never in the task: a payload that could choose its own
provider would choose the operator's bill. When the model cannot answer, the script
exits non-zero with the failure kind, so the queue records a real failure instead of a
made-up answer.

Evidence (2026-12-11): the `capability-probe` workflow submits one task for this
capability into the real queue, drains the service, and the task came back `completed`
with a full Arabic answer.

## manus - a read-only web agent, and the Manus API

`scripts/web_task.py` is the stand-in for a browser-execution agent. It plans with the
model, fetches public pages (bounded: four fetches, 200 kB and 20 s per page), feeds
them back, and answers. It has no code path to sign in, fill a form, post, message
anyone or pay, so a task that needs one fails honestly instead of half-doing it.

Evidence (2026-12-11): the same probe asked it to open `https://example.com` and name
the main heading; it came back `completed` with "Example Domain".

### The Manus API is deferred

The owner approved creating a Manus API key on his own account. Two attempts on
2026-12-11 ended the same way:

* Google sign-in for `ada4122007@gmail.com` passed the phone check, and Manus accepted
  the OAuth return, but no session was created: the account does not exist.
* The email route asked for a password, which means a new account, and after the
  emailed verification code was accepted Manus answered: "Sign-up isn't available
  right now. Contact support if you need help."

So the API path is closed until Manus reopens sign-up or the owner has an existing
account. No key exists, and nothing on his account was changed. If it reopens, the
worker to write is `scripts/manus_task.py` against `https://api.manus.ai` with the
`x-manus-api-key` header, and the capability swaps in with no change to the room.
