---
id: cloudflare-workers-ai
name: Cloudflare Workers AI
url: https://developers.cloudflare.com/workers-ai/
what: free model inference (gpt-oss, llama, glm) through the owner's own Cloudflare account
use_when: a task needs a model and the Gemini key is out of quota, or a second opinion is wanted
needs_from_user: nothing - the account already exists, no card on it
execution: api
status: ready
api: OpenAI-compatible https://ai-gateway.ada4122007.workers.dev/v1 with the CLOUDFLARE_AI_TOKEN secret (the gateway Worker holds the AI binding)
---

Free tier: 10,000 neurons a day on this account, no card. The room reaches it through
its own Worker `ai-gateway` (Cloudflare account 97f421e50dda65a981dde4fe150edb6e), which
is a plain OpenAI-compatible door: the room sends `Authorization: Bearer <secret>`, the
Worker holds the `AI` binding, so no Cloudflare token ever reaches GitHub.

Verified live on 2026-12-11:
- `@cf/openai/gpt-oss-120b` - real Arabic answer, usage reported 7.36 neurons for one
  short call, so the free tier is roughly a thousand such calls a day.
- `@cf/openai/gpt-oss-20b`, `@cf/zai-org/glm-4.7-flash`,
  `@cf/meta/llama-3.3-70b-instruct-fp8-fast` all answered 200.
- `@cf/qwen/qwen3-30b-a3b-instruct-2507` and `@cf/google/gemma-4-27b-it` answered
  "No such model" - those ids from the brief are wrong; find the real ones in the
  Workers AI catalog before using them.
- The room's own client (`build_client` with `EXTRA_PROVIDERS=cloudflare`) returned
  clean Arabic prose, not JSON.

Limits: a reasoning-heavy model can spend its whole `max_tokens` on reasoning and
return empty content - give it at least 300 tokens. The gateway unwraps the
`{"response": ...}` / `{"text": ...}` shapes some models return.
