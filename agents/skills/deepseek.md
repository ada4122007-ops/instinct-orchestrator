---
id: deepseek
name: DeepSeek
url: https://openrouter.ai/deepseek
what: DeepSeek models through OpenRouter
use_when: a task wants strong cheap reasoning
needs_from_user: credits on the OpenRouter account, or a DeepSeek account with a card
execution: api
status: needs_key
api: OpenRouter (OPENROUTER_API_KEY) - every deepseek call answers 402, and the catalog has no deepseek free variant
---

**When:** an agent wants DeepSeek models (strong cheap reasoning).

**State:** needs_key. Tested 2026-12-11 through the OpenRouter key: the catalog has
no `deepseek/...:free` model at all (checked every id containing "deepseek"), and a
real call to `deepseek/deepseek-v4.1-flash` returns **402 "Insufficient credits.
This account never purchased credits."** DeepSeek's own API needs a separate account
and card. No free path today.

**Do not** claim a free DeepSeek tier; there is none on this account.
