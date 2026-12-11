---
id: mistral
name: Mistral
url: https://console.mistral.ai/
what: European-hosted chat and embedding models
use_when: a task wants a second model provider or embeddings
needs_from_user: nothing yet - the account needs a paid subscription first
execution: api
status: needs_payment
api: Mistral /v1/chat/completions with MISTRAL_API_KEY (present, but the account has no subscription)
---

**When:** an agent needs a European-hosted chat or embedding model.

**State:** needs_payment. Account `ada4122007@gmail.com` created and email-verified
2026-12-11, AI Studio terms accepted, key `mstrl_...` saved in the vault and set as
the GitHub secret `MISTRAL_API_KEY`. `GET /v1/models` answers 200, but
`POST /v1/chat/completions` returns **402 "You need a subscription to access this
API." (code 2314)**. Owner decided 2026-12-11: no payment, park it.

**Do not** retry it expecting a different answer until a card is on the account.
