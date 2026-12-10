# P5: Retry-After, backoff, and global retry caps

The model chain used to walk: the first entry that failed in a walkable way was
abandoned immediately and the next provider was asked. Nothing waited, nothing was
retried, and a provider that said "come back in 30 seconds" was simply dropped for the
rest of the run. This item gives the router a policy: it honours what the provider asks
for, backs off on its own when there is nothing to honour, and spends a bounded number
of calls and a bounded amount of time on the whole call, not per provider.

## What the router does now

| failure | what happens |
| --- | --- |
| 429 with `Retry-After` | wait that window, retry the same entry once, then fall back. A window longer than `MODEL_RETRY_AFTER_MAX_S` is not shortened and not ignored: the provider is left out for the window it asked for and the chain falls over |
| 429 without a window | no retry; the provider is put in a cooldown and left out of the chain for `MODEL_QUOTA_COOLDOWN_S` |
| 5xx with `Retry-After` | wait the provider's window, then retry the same entry once; the router never re-asks before a window the provider declared, and a window it will not wait for leaves that provider out for the window instead of retrying early |
| 5xx without a window, timeout, unreadable 200 | computed backoff (`base * 2^n`, capped), retry the same entry once, then fall back |
| 200 with an empty body (`empty_response`) | retry once, then fall back; a separate class from an unreadable body |
| 404 (model does not exist) | never retried; remembered for the process, as before |
| 401 | never retried; the provider is dropped and the chain continues, because a bad key on one provider must not kill the task. If every provider rejects its key, the call fails with one configuration error that names each of them |
| 403 | never retried, but it does fail over: a refusal to serve this caller is that provider's configuration fault, and another provider may serve the request |
| 400 | final for the request: another provider would reject it the same way |
| a content refusal | final and never routed elsewhere: asking a second provider the same question to get a different answer would use fallback to bypass a policy decision |
| an invalid output schema | one repair attempt belongs to whoever asked for the shape; the router neither retries the provider nor walks |

Two caps apply to the whole `generate()` call:

- `MODEL_MAX_ATTEMPTS` (default 4) counts every provider call in the chain. A chain of
  five providers does not get five times the attempts of a chain of one.
- `MODEL_MAX_ELAPSED_S` (default: none) bounds wall-clock time for the call, and the
  caller's own `timeout` always applies on top. A wait is only taken when it still lands
  inside the caller's deadline; a provider whose window is longer than the task can
  afford is skipped rather than stalled on.

## Where the code lives

- `parse_retry_after` / `retry_after_from` in `orchestrator/modelclient.py` read the
  header in both RFC 9110 forms (seconds and HTTP-date) and return `None` for anything
  unusable, so a garbled header never turns into a silent wait.
- Each adapter sets `retry_after` on the error it raises. The router never sees a
  provider's own error shape, only the taxonomy and the window.
- `RetryPolicy` holds the caps, the backoff, the cooldown and the injected clock and
  sleep. Every wait actually taken is recorded in `policy.waits` and summarised per
  entry in `last_call()["skipped"]` (`retries`, `waited_s`), so the task evidence shows
  what the router spent.
- `retry_policy_from(environ)` reads the knobs, and `build_client` attaches the policy to
  every production chain. A value that does not parse falls back to the default, so one
  typo cannot leave a chain with no cap at all.

## Knobs

| variable | default | meaning |
| --- | --- | --- |
| `MODEL_MAX_ATTEMPTS` | 4 | provider calls per `generate()`, chain-wide |
| `MODEL_RETRIES_PER_ENTRY` | 1 | retries of one entry before the router moves on |
| `MODEL_BACKOFF_BASE_S` | 0.5 | first computed wait, doubled per retry |
| `MODEL_BACKOFF_MAX_S` | 8.0 | ceiling for a computed wait |
| `MODEL_MAX_ELAPSED_S` | none | wall-clock cap for the whole call |
| `MODEL_QUOTA_COOLDOWN_S` | 60 | how long a 429 with no window keeps a provider out |
| `MODEL_RETRY_AFTER_MAX_S` | 120 | the longest provider window this router will wait for. A longer window is never shortened and never ignored: the provider is skipped for the window it asked for. `0` means "never wait" (skip and fall over), not "retry at once"; `none`/unset means no ceiling |

## A window the router will not wait for

A `Retry-After` is the provider's instruction, so the router either obeys it or stays
away; it never edits it down to something more convenient. When the declared window is
longer than `MODEL_RETRY_AFTER_MAX_S` (or the ceiling is `0`, meaning this router never
waits), the entry is not retried at all, the provider is put in a cooldown for the window
it asked for, and the chain moves to the next provider. That is the difference between an
operator setting a cap and an operator accidentally turning a rate limit into an instant
retry loop: the cap decides whether we wait, never whether we wait less.

## Where the one repair attempt lives

`invalid_output_schema` is final for the router: it does not retry the provider and it
does not walk to another provider, because a different provider answering the same
question is how fallback becomes a way to shop for a different answer. The one repair
attempt the contract asks for belongs to whoever asked for the shape, and it is exactly
one:

- `orchestrator/agent.py` — `_call()` makes one repair call through `_repair()` when the
  first reply does not parse, records `result["repaired"] = True`, and never loops.
- `orchestrator/pipeline.py` — `_review()` makes at most one `review-N-repair` call and
  returns `path` as `first`, `repair` or `unstructured`; an unstructured second reply is
  reported, not repaired again.

## The error classes and what the router does with each

| class | retry? | fall over? |
| --- | --- | --- |
| `rate_limit` (429 with a window) | once, after the window | yes, after that |
| `quota_exhausted` (429 without a window) | no | yes; the provider cools down |
| `server_error` (5xx) | once, after the window or the curve | yes |
| `timeout` | once, after the curve | yes |
| `malformed_output` | once | yes |
| `empty_response` | once | yes |
| `invalid_output_schema` | no | no (one repair attempt belongs to the consumer) |
| `content_refusal` | no | no |
| `bad_request` (400) | no | no |
| `auth_invalid` (401) | no | yes, and a chain of them ends as one configuration error naming each provider |
| `forbidden` (403) | no | yes |
| `not_found` (404, model does not exist) | no | yes, and the model is remembered as dead for the process |

## A test whose expectation changed on purpose

`tests/test_stage7.py` and `tests/test_stage9.py` each had a test asserting that an auth
failure ended the chain. That encoded single-provider behaviour from before the router
existed. With a fallback chain, a bad key on one provider must not kill the task, so those
tests now assert the provider is dropped, never retried, and the next one answers; a new
test covers the case where every provider rejects its key and the task fails with the
configuration error. The reason is written in each test as well, so a later reader does
not read the change as an accident.

## What this is not

- **Not a queue-level retry.** The task retry policy (`orchestrator/policy.py`) still
  decides how many times a task attempt is repeated. This policy only decides how one
  model call spends its providers, and it never re-runs a task.
- **Not persistent.** The cooldown and the "this model does not exist" memory live in the
  process. A restart forgets both; the attempt history in the task evidence is the
  durable record.
- **Not a sandbox or a fairness mechanism.** It bounds calls and time; it does not bound
  cost, and it does not stop one task from consuming the providers it is allowed to use.
- **No retries for a single-model client.** A bare `GeminiModelClient` has no router above
  it, so it gets no retries. That is the same shape as before, and a production run with
  one chain entry is already refused at start (`provider_count_problem`).
- **Not enabled by default on a bare chain.** `FallbackChain(entries)` without a policy
  behaves exactly as it did before this change, which is what mocks and every existing
  test rely on; `build_client` is where a production chain gets the real policy, and a
  test asserts that.
