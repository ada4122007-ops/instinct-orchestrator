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
| 429 with `Retry-After` | wait that window (clamped by `MODEL_RETRY_AFTER_MAX_S`), retry the same entry once, then fall back |
| 429 without a window | no retry; the provider is put in a cooldown and left out of the chain for `MODEL_QUOTA_COOLDOWN_S` |
| 5xx, timeout, unreadable 200 | computed backoff (`base * 2^n`, capped), retry the same entry once, then fall back |
| 404 (model does not exist) | never retried; remembered for the process, as before |
| 401/403, 400, a refusal | never retried and never walked to another provider: the request or the key is wrong, and routing a refusal elsewhere would be a policy bypass |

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
| `MODEL_RETRY_AFTER_MAX_S` | 120 | a window longer than this is clamped; `0` disables honouring it |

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
