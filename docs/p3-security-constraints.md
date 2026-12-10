# P3 security constraints (known limits, recorded on purpose)

A constraint is written here when the implementation is accepted with a known limit,
so the limit is neither forgotten nor mistaken for a guarantee the system does not
have. Each entry says what the limit is, why it was accepted, and what would close it.

## C-1: the revocation check is not atomic with acceptance

**What the system guarantees.** A result is refused when the worker was already revoked
when its result was read: the runner asks P2's live revocation set
(`is_revoked(worker_id)`) before it reads the result file or trusts the signature, and
a revoked worker's result closes the attempt as a permanent failure (`revoked`). A
revocation that arrives after a result was accepted does not change that accepted
result.

**What it does not guarantee.** The check and the acceptance are two steps: the check
runs when the result is read, and the attempt reaches its terminal state afterwards.
A revocation that lands in that gap can still be followed by acceptance of that one
result. The window is short - the time between reading the result file and the
attempt's state transition - but it exists, and revocation must not be described as
atomic or as safe against every interleaving.

**Why it was accepted.** Closing the gap means a second check inside the terminal
transition, which changes the completion path that the rest of the orchestrator
depends on. That is a change of its own scope, with its own tests, and it was
deliberately not folded into this item.

**What would close it.** A second `is_revoked` check performed in the same transaction
that writes the terminal state, with tests that interleave revocation between the read
and the transition.

## C-2: one master, no per-worker key rotation

Rotating the master rotates every worker's key. Rotating a single worker's key while
keeping its identity is not supported; a worker can be given its own key through
`auth_key_env`, or the master can be rotated for everyone. Deferred by decision, not
by oversight. See `docs/p3-key-rotation.md`.
