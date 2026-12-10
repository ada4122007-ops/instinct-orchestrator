# P7: the provider registry (draft)

`docs/p4-provider-contract.md` describes the rules a provider layer has to hold. This
item starts implementing them, in the smallest piece that stands on its own: the layer
that decides **which providers may be asked, what they may be asked, and in what order**.
It is deliberately not wired into `build_client` yet, and it adds no provider: that is
the next step, after this one is reviewed.

## What it enforces

| rule from the contract | how |
| --- | --- |
| one entry per connection boundary | `ProviderEntry.boundary` is (provider, base URL, key variable). Two entries with the same boundary are one provider, however many model names they carry; a different base URL or key is a second boundary. |
| `allowed_tasks` is two constraints | the registry holds the consumer's list; each entry holds its own. Routing happens only inside the intersection. An entry with no list accepts whatever the consumer may request, and the consumer's list still applies, so neither side can widen the other. |
| the fallback order is explicit | `fallback_order` names the providers in the order they may be tried. An enabled provider the order does not name is never used, and nothing is inferred from configuration order or from the order models were listed in. |
| `auth_invalid` excludes operationally | `exclude(provider, reason)` takes a provider out of the chain for the process, keeps the reason, and leaves `enabled` in the configuration alone. `reinstate()` is for an operator who fixed the key. |
| no key in the layer | an entry carries the *name* of the environment variable that holds its key, never the key. |

`chain_entries(task)` returns entries shaped for the existing `FallbackChain`, so the
retry and backoff policy from P5 applies unchanged: this layer selects, the chain spends.

## What it does not do yet

- **It is not wired in.** `build_client` still builds a chain directly from the
  environment. Wiring it is a behaviour change and belongs with the next item, after this
  layer is reviewed.
- **No real provider is added.** The tests build every entry around a mock; nothing here
  contacts a network or reads a key.
- **Three different things stay different.** *More models* on one endpoint is the same
  boundary: models live inside the entry, and a second entry on the same boundary adds
  nothing. *A second credential* (a different key variable) on the same endpoint is a
  second boundary on purpose, because it is a second connection with its own health and
  its own capacity. *A second endpoint* is a second boundary for the same reason. Naming
  a provider once in `fallback_order` puts every boundary it owns in the chain, in
  configuration order, so a second key is never silently dropped.
- **Declared values are validated at construction.** `health` is `ok`, `degraded`, `down`
  or `None`; anything else raises. `allowed_tasks` must be a collection of non-empty task
  names -- a bare string is refused, because `frozenset("chat")` would quietly become four
  one-letter tasks. The `make` factory is not part of the connection identity: two entries
  that agree on everything else collapse to the first, and the first factory is used.
- **A repeated connection is either identical or refused.** Listing the same boundary
  twice with the same settings collapses to one entry. Listing it twice with different
  models, tasks or limits raises `ProviderError` naming both settings: silently keeping
  the first would drop the second entry's models or task list, which is the kind of quiet
  loss this layer exists to prevent.
- **Health and capacity move per connection.** `mark_health(entry, state)` and
  `mark_inflight(entry, n)` update that boundary only; passing a provider name is the
  explicit bulk form that updates every boundary that provider owns. `is_excluded` answers
  for the target it is given: an entry asks about its own connection, a name asks whether
  every one of that provider's connections is out.
- **A rejected key excludes a connection, not a provider.** `exclude(entry, reason)`
  takes out the boundary whose credential failed; `exclude("provider", reason)` is the
  blunt instrument an operator uses to take the whole provider out. `is_excluded` answers
  for the target given, so one bad key never hides a working second connection.
- **Health and capacity are declared, never assumed.** An entry carries `health`
  (`ok` / `degraded` / `down`) and an optional `capacity` with its current `inflight`
  count. An entry that declares nothing has unknown health, and unknown is not available:
  it is left out with the reason "health unknown" rather than treated as usable. `None`
  capacity means the connection declared no limit; a full connection is left out with its
  counts in the reason. `mark_health` and `mark_inflight` update the registry without
  rebuilding it, so a later item can feed observations in without changing this shape.
- **An empty `allowed_tasks` allows nothing.** `None` means the provider declares no
  restriction of its own; `[]` is a restriction to nothing and is never read as "any
  task".
- **The task names are not declared by the service yet.** `consumer_tasks` is a parameter
  with no default caller; the service has to say which task names it may request before
  the intersection means anything in production.
- **The schema check/repair question from the contract is still open** (adapter or router)
  and is not touched here.

## Tests

`tests/test_p7_provider_registry.py` (36, offline): order comes from `fallback_order` and
not from configuration order; an enabled provider outside the order is skipped with its
reason; the intersection filters both ways; a task the consumer may not request is refused
outright; nothing eligible is an error that names each reason; exclusion keeps its reason
and does not touch the entry; a chain built from the registry runs, falls back on a
failure, and leaves an excluded provider out entirely; two entries on one boundary are one
provider while a second base URL or key is a second boundary; unknown health, a down or
degraded provider and a full connection are each left out with their reason while a free
one is chosen; an entry with no declared capacity is not capped; health and in-flight
counts can be updated in place; an empty `allowed_tasks` allows nothing; more models on
one endpoint stay one boundary while a second key or endpoint is a second boundary, one
rejected key leaves the provider's other connection usable, and excluding a provider name
takes out all of its boundaries; the same connection listed twice with the same settings
collapses while two entries that disagree are refused; health updated on one connection
leaves its sibling alone, and the provider-name form updates both; an unknown health state
and a bare-string or non-name `allowed_tasks` are refused at construction, and a differing
factory does not make a second connection.
