"""Provider registry: which provider may be asked what, and in which order.

`modelclient.FallbackChain` decides how one call spends the providers it is given:
retries, backoff, and when to walk on. This module decides which providers it is given
at all, and it carries the rules the provider contract states
(`docs/p4-provider-contract.md`):

- **One entry per connection boundary.** An entry is a base URL plus a key plus its
  settings, with the models listed inside it. Two entries for the same boundary are the
  same provider, however many model names they carry.
- **`allowed_tasks` is two constraints.** The consumer declares the tasks it may request
  and the provider declares the tasks it may be asked to do; routing happens only inside
  the intersection, and neither side can widen the other.
- **The order is explicit.** `fallback_order` names the providers in the order they may
  be tried. A provider that is enabled but not named is never used, and nothing is
  inferred from file order or from the order the models were listed in.
- **An auth failure excludes a provider operationally.** A 401 or 403 takes the provider
  out of the chain for the process, records why, and does not flip `enabled` in the
  configuration: a person decides that, and the reason is visible.

No provider is contacted here and no key is read here. An entry carries the name of the
environment variable that holds its key, never the key itself.
"""


HEALTH_STATES = frozenset({"ok", "degraded", "down"})


class ProviderError(Exception):
    """The registry cannot produce a usable chain."""


class ProviderEntry:
    """One connection boundary, with the models reachable through it.

    ``make(model)`` builds the client for one model, which keeps this module free of any
    transport detail: a test passes a factory that returns a mock, the service passes one
    that returns a real client.
    """

    def __init__(self, provider, *, models, make, base_url=None, key_env=None,
                 allowed_tasks=None, enabled=True, notes=None,
                 health=None, capacity=None, inflight=0):
        if not provider or not isinstance(provider, str):
            raise ProviderError("a provider entry needs a provider name")
        models = [m for m in (models or []) if isinstance(m, str) and m.strip()]
        if not models:
            raise ProviderError("provider %r has no models" % provider)
        if not callable(make):
            raise ProviderError("provider %r needs a make(model) callable" % provider)
        self.provider = provider
        self.models = models
        self.make = make
        self.base_url = (base_url or "").strip() or None
        self.key_env = (key_env or "").strip() or None
        if allowed_tasks is not None:
            if isinstance(allowed_tasks, str):
                # A bare string is iterable, and frozenset("chat") would silently become
                # four one-letter tasks.
                raise ProviderError("provider %r: allowed_tasks must be a collection of "
                                    "task names, not a string" % provider)
            for task in allowed_tasks:
                if not isinstance(task, str) or not task.strip():
                    raise ProviderError("provider %r: allowed_tasks entries must be "
                                        "non-empty task names, got %r" % (provider, task))
        self.allowed_tasks = None if allowed_tasks is None else frozenset(allowed_tasks)
        self.enabled = bool(enabled)
        self.notes = notes or ""
        # Health and capacity are declared, never guessed. ``health`` is "ok", "degraded"
        # or "down"; ``None`` means nobody said, and an entry nobody vouched for is not
        # treated as available. ``capacity`` is the number of concurrent calls this
        # connection allows, ``None`` meaning it declared no limit.
        if health is not None:
            state = str(health).strip().lower()
            if state not in HEALTH_STATES:
                raise ProviderError("provider %r: health must be one of %s or None, got %r"
                                    % (provider, ", ".join(sorted(HEALTH_STATES)), health))
        self.health = None if health is None else str(health).strip().lower()
        self.capacity = None if capacity is None else max(0, int(capacity))
        self.inflight = max(0, int(inflight))

    @property
    def boundary(self):
        """The identity of the connection: the same base URL and key variable is one provider."""
        return (self.provider, self.base_url or "", self.key_env or "")

    @property
    def settings(self):
        """Everything about this entry except which connection it is.

        Two entries on one boundary are the same provider only if this matches: otherwise
        one of them would be silently dropped along with its models or its task list.
        """
        return (tuple(self.models), self.allowed_tasks, self.enabled, self.health,
                self.capacity, self.inflight, self.notes)

    @property
    def available(self):
        """Whether this entry may be used right now, from what it declared."""
        if self.health != "ok":
            return False
        if self.capacity is not None and self.inflight >= self.capacity:
            return False
        return True

    @property
    def unavailable_reason(self):
        if self.health is None:
            return "health unknown: nothing vouched for this connection"
        if self.health != "ok":
            return "health is %r" % self.health
        if self.capacity is not None and self.inflight >= self.capacity:
            return "at capacity (%d/%d in flight)" % (self.inflight, self.capacity)
        return None

    def allows(self, task):
        """Whether this provider may be asked to do `task`.

        An entry that declares no `allowed_tasks` accepts any task the consumer may
        request; the consumer's own list is applied separately by the registry, so the
        two constraints stay independent and neither overrides the other.
        """
        return self.allowed_tasks is None or task in self.allowed_tasks

    def client(self, model):
        return self.make(model)

    def __repr__(self):
        return "<ProviderEntry %s %s models=%d>" % (self.provider, self.base_url or "-",
                                                    len(self.models))


class ProviderRegistry:
    """The entries, the order they may be tried in, and who is currently excluded.

    `excluded` is per process and never written back to the configuration: a 401 means a
    person has to look at the key, not that the provider should be silently disabled
    everywhere for good.
    """

    def __init__(self, entries, *, fallback_order=None, consumer_tasks=None):
        self.entries = list(entries or [])
        self.consumer_tasks = None if consumer_tasks is None else frozenset(consumer_tasks)
        self.excluded = {}          # provider -> reason
        order = list(fallback_order) if fallback_order is not None else [e.provider for e in self.entries]
        self.fallback_order = order

    # -- eligibility ---------------------------------------------------- #
    def boundaries(self):
        """One entry per connection boundary, in configuration order.

        A repeated boundary is only collapsed when the two entries say the same thing:
        the same models, the same tasks, the same settings. Two entries that share a
        connection but disagree about its models, its tasks or its limits are a
        configuration mistake, and guessing which one the operator meant is how a provider
        silently loses a model or a task. That case raises instead.
        """
        seen, out = {}, []
        for entry in self.entries:
            first = seen.get(entry.boundary)
            if first is None:
                seen[entry.boundary] = entry
                out.append(entry)
                continue
            if first.settings != entry.settings:
                raise ProviderError(
                    "two entries for the same connection %s disagree (%r vs %r); "
                    "keep one, or give the second its own base URL or key variable"
                    % (entry.provider, first.settings, entry.settings))
        return out

    def _ordered(self):
        """Entries in `fallback_order`; an entry the order does not name is left out on
        purpose, because an enabled provider is not permission to use it.

        `fallback_order` names providers, and a provider may own more than one connection
        boundary (a second key, a second region). Naming it once puts all of its
        boundaries in the chain, in configuration order, so a second credential is not
        silently dropped just because the order names providers rather than connections.
        """
        by_provider = {}
        for entry in self.boundaries():
            by_provider.setdefault(entry.provider, []).append(entry)
        ordered = []
        for name in self.fallback_order:
            ordered.extend(by_provider.pop(name, []))
        return ordered

    def eligible(self, task):
        """Entries that may serve `task`, in the declared order, with the reason each was
        left out."""
        if self.consumer_tasks is not None and task not in self.consumer_tasks:
            raise ProviderError("this consumer may not request task %r (it may request %s)"
                                % (task, ", ".join(sorted(self.consumer_tasks)) or "nothing"))
        chosen, left_out = [], []
        named = set(self.fallback_order)
        for entry in self.boundaries():
            if entry.provider not in named:
                left_out.append((entry.provider, "not in fallback_order"))
        for entry in self._ordered():
            if not entry.enabled:
                left_out.append((entry.provider, "disabled in the configuration"))
            elif entry.boundary in self.excluded:
                left_out.append((entry.provider, "excluded: %s" % self.excluded[entry.boundary]))
            elif not entry.available:
                left_out.append((entry.provider, entry.unavailable_reason))
            elif not entry.allows(task):
                left_out.append((entry.provider, "its allowed_tasks does not include %r" % task))
            else:
                chosen.append(entry)
        return chosen, left_out

    def chain_entries(self, task):
        """Entries shaped for `FallbackChain`, in order, one per eligible boundary."""
        chosen, left_out = self.eligible(task)
        if not chosen:
            raise ProviderError("no provider may serve task %r: %s" % (
                task, "; ".join("%s %s" % (p, why) for p, why in left_out) or "no providers configured"))
        out = []
        for entry in chosen:
            for model in entry.models:
                out.append({"provider": entry.provider, "model": model,
                            "make": (lambda e=entry, m=model: e.client(m))})
        return out

    # -- operational exclusion ------------------------------------------ #
    def mark_health(self, target, health):
        """Record a health observation for one connection, for the next eligibility pass.

        `target` is a `ProviderEntry`, a boundary tuple, or a provider name; a name updates
        every connection that provider owns, which is the explicit bulk form.
        """
        state = None if health is None else str(health).strip().lower()
        for boundary in self._boundaries_of(target):
            for entry in self.entries:
                if entry.boundary == boundary:
                    entry.health = state

    def mark_inflight(self, target, inflight):
        """Record how many calls one connection currently has in flight."""
        count = max(0, int(inflight))
        for boundary in self._boundaries_of(target):
            for entry in self.entries:
                if entry.boundary == boundary:
                    entry.inflight = count

    def exclude(self, target, reason="auth rejected"):
        """Take a connection out of the chain for this process and remember why.

        `target` is a `ProviderEntry`, a boundary tuple, or a provider name. A name is the
        blunt instrument: it excludes every boundary that provider owns, which is what an
        operator means by "stop using this provider". A rejected key is not that -- one bad
        credential says nothing about the provider's other connection -- so a caller that
        knows which connection failed passes the entry and leaves the rest alone.
        """
        for boundary in self._boundaries_of(target):
            self.excluded[boundary] = reason

    def reinstate(self, target):
        """Put a connection back, for an operator who fixed the key."""
        for boundary in self._boundaries_of(target):
            self.excluded.pop(boundary, None)

    def is_excluded(self, target):
        boundaries = self._boundaries_of(target)
        return bool(boundaries) and all(b in self.excluded for b in boundaries)

    def _boundaries_of(self, target):
        if isinstance(target, ProviderEntry):
            return [target.boundary]
        if isinstance(target, tuple):
            return [target]
        return [e.boundary for e in self.boundaries() if e.provider == target]
