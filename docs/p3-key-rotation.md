# Rotating the master secret

One master secret, one key per worker. Rotating the master rotates every worker's
key; there is no way to rotate a single worker's key while keeping its identity, and
that is deliberate for this stage (see the last section).

## Procedure

1. Put the new secret in the variable named by `auth_master_env` and restart the
   service. The runner derives each worker's key when it is built, which happens at
   start, so the next start is what picks up the new value.
2. Every worker dispatched after that start signs with the key derived from the new
   master. The verifier derives the same key from the same worker id, so nothing else
   has to change: no worker id changes, no config entry changes, no rebuild.
3. A result signed under the old master is refused afterwards as `mac mismatch`. It is
   not accepted on the strength of having been valid before the rotation.

## What happens to work that was in flight

An attempt that was already dispatched when the operator rotated keeps the key it was
given: the key was derived when the runner was built, and the worker process holds
that key for its lifetime. So the attempt finishes and its result verifies against the
key the runner still holds, and the rotation applies from the next service start.
`tests/test_p3_key_rotation.py` pins exactly this, so the behaviour is a stated
property rather than whatever the code happened to do.

The consequence to keep in mind: rotating the master does not cut off a running
attempt, it cuts off the next one. If an operator needs a worker's results refused
immediately, that is revocation (`revoked_workers`), which is checked when the result
arrives, not rotation.

## Why a single worker's key cannot be rotated on its own

A worker's key is a pure function of the master and its worker id. Changing the key
without changing the id would mean keeping a second secret per worker, which is a
different design: per-worker secrets in the config instead of one master. That was
judged an operational improvement, not a requirement of this stage, and it is deferred
by decision rather than forgotten. Today, the ways to change one worker's key are:

- give that worker an explicit key through its own `auth_key_env`, which replaces the
  derived key for that worker and leaves the others on the master; or
- rotate the master, which changes everyone's key at once.

## What rotation does not do

Rotation does not revoke a worker, does not cancel a running attempt, and does not
change what a signature proves. A signature still only proves that the holder of the
key derived for that worker id signed this document, unchanged; whether the work was
done correctly is still the independent verifier's question.
