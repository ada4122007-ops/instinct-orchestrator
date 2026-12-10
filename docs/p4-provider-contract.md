# Provider contract and error taxonomy (design only)

This is the design step that comes before any provider is added: what a provider is
to the orchestrator, what an adapter must return, and how failures are classified.
No provider is wired to a real key by this document, and the mock path is unchanged.

## Three layers, kept separate

1. **Consumers** - the workers and verifiers that need text: `ModelWorker`,
   `ProseVerifier`, the analyst (off by default), the reviewer model in the GitHub
   runner. They call `ModelClient.generate(prompt, timeout=...)` and nothing else.
2. **Router** - the fallback chain. It owns the order, what counts as a failure worth
   falling back on, and what a caller is told when everything fails.
3. **Protocol adapters** - one per wire protocol, not one per company: the native
   Gemini protocol, the OpenAI-compatible protocol (which covers most providers and
   local servers), and the mock. A company that speaks a protocol already covered is a
   configuration entry, not a new class.

## A provider is a configuration entry

| field | meaning |
| --- | --- |
| `provider_id` | stable name used in config, logs and evidence |
| `protocol` | `gemini` or `openai_compat` - which adapter speaks to it |
| `base_url` | endpoint; absent means the adapter's default |
| `key_env` | name of the environment variable holding the key - never the key itself |
| `models` | ordered model ids to try, most preferred first |
| `allowed_tasks` | which tasks this provider may be asked to do; a consumer's own allowed set is a second limit, and routing needs both |
| `timeout_s` | per-call timeout |
| `max_tokens` | output cap |
| `retries` | attempts before the router falls back |
| `fallback_order` | position in the chain; explicit, never alphabetical |
| `enabled` | off by default, so adding a provider never changes behaviour until switched on |

Nothing in this table is a secret. A key is read from `key_env` at call time, is
scrubbed from errors, and never appears in a result, a log or a task file.

## Error taxonomy

Every adapter maps what the provider said onto one of these, and the router decides
from the class alone:

| class | cause | router behaviour |
| --- | --- | --- |
| `rate_limit` | 429 with a retry window | retry after the window, then fall back |
| `quota_exhausted` | 429 without a window, or a quota error | fall back; long floor before retrying this provider |
| `auth_invalid` | 401 | do not retry; disable the provider and surface it |
| `forbidden` | 403 | treat as a configuration fault; fall back and surface it |
| `bad_request` | 400 | final for this request; do not fall back blindly, the request is wrong |
| `context_length` | 413 or a context-window error | shrink the prompt once, then fall back |
| `server_error` | 5xx | limited retry, then fall back |
| `timeout` | no answer inside `timeout_s` | limited retry, then fall back |
| `malformed_output` | a 200 with nothing usable | retry once, then fall back |
| `content_refusal` | the provider refused on policy grounds | final; never routed to another provider to get a different answer |
| `invalid_output_schema` | the answer does not fit the expected shape | one repair attempt, then fail |
| `empty_response` | a 200 with an empty body | retry once, then fall back |

Two rules that are easy to get wrong and are therefore stated here:

- A 200 is not success. Success means text that the consumer can use; an empty or
  unusable body is `malformed_output` or `empty_response`, never a silent pass.
- A refusal is an answer. Routing a refused request to a second provider to obtain a
  different answer would be using fallback to bypass a policy decision, and is not
  allowed.

## Decisions taken after review

- **`allowed_tasks` is two constraints, not one.** The consumer declares the tasks it
  may request; the provider declares the tasks it may be asked to do. The router
  routes only inside the intersection and never overrides either side.
- **Attempt history has two levels.** The task's evidence carries a summary: provider
  id, model id, attempt order, result class, retry count, whether the router moved on,
  and the final outcome. Operational logs carry the technical detail. Neither carries
  keys, auth headers, secrets, raw provider responses, or full prompts and answers by
  default.
- **An aggregator is one entry per connection boundary.** One entry per distinct base
  URL, key and settings, with its models listed inside it; several entries only when
  those boundaries really differ. The entry's identity follows the connection and
  auth boundary, not the company name or the number of models.
- **The adapters own the error mapping.** The router never sees a provider's own error
  shape; each adapter converts its protocol's response into the taxonomy above.
- **Retries are capped globally, not only per provider.** A total attempt cap and a
  total time cap, `Retry-After` honoured, and no retry past the consumer's own deadline.
- **The consumer contract stays `generate(prompt, timeout) -> str`.** Success returns
  usable text; total failure raises one unified error; a refusal raises a final refusal
  error. No HTTP codes or company-specific exceptions reach a consumer. Where a
  response has to fit a schema, the check and the repair attempt live inside the
  adapter or the router; no new parameter is added to the consumer interface without a
  stated reason.
- **`auth_invalid` excludes a provider operationally, not permanently.** It leaves the
  current chain, is marked as needing an operator, and the reason shows in the task
  evidence and the logs; `enabled` in the configuration is not flipped automatically.
- **The fallback order is explicit.** No provider outside `fallback_order` is ever used,
  however enabled it is, and the order is never inferred from file order.

## What must not change

- The mock path stays, and stays the default in tests.
- Keys never reach a worker: the existing `forbid_env` rule covers provider keys too.
- The signature and verification path is untouched by this design: a model provider
  produces text, and text is verified by the independent verifier exactly as before.
- Adding a provider must not change any existing behaviour until it is enabled and
  named in a chain.

## Open questions

1. Where exactly the schema check and repair attempt live for consumers that need
   structured output: inside the adapter, or in the router as a post-processing step.
   Decided in principle that it is not a new consumer parameter; not yet decided which
   of the two owns it.
