---
id: cohere
name: Cohere
url: https://dashboard.cohere.com/
what: Cohere command models (command-a-plus and friends) on a free trial key
use_when: a task wants a second opinion from a non-OpenAI family, or the free daily budget of the other providers is spent
needs_from_user: a free trial key from dashboard.cohere.com (email signup, no card)
execution: api
status: needs_key
api: Cohere v2/chat with COHERE_API_KEY (its own shape, not OpenAI - the room has a CohereClient for it)
---

Trial keys are free and rate limited (Cohere's docs: trial keys are free but limited;
the widely quoted trial limit is 1,000 calls a month at 20 a minute - confirm on the
dashboard once a key exists, since the number is theirs to change).

The room is ready for it: `CohereClient` in `orchestrator/modelclient.py` speaks
`POST https://api.cohere.com/v2/chat`, reads
`message.content[].text`, and maps errors onto the same taxonomy as every other
provider (401/403 permanent auth, 429/5xx retryable, 4xx permanent, timeouts
retryable). `EXTRA_PROVIDERS=cohere` plus `COHERE_API_KEY` puts it in the model
chain with no other change; `tests/test_stage9.py::TestCohereClient` holds the
parsing, the error mapping and the chain wiring offline.

State `needs_key`: what is missing is only the key. Without it every call fails as
`ModelAuthError` before any network use, which is the honest state.
