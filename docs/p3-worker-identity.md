# One signing key per worker

A single key handed to every worker cannot say which worker signed a result: any
worker holding it can produce a result that verifies for any other. This document
records the change that gives each worker its own key, and states plainly what the
signature proves and what it does not.

## The design

- **One master secret, one key per worker.** The operator keeps a master secret in
  one environment variable (`auth_master_env`, e.g. `ORCH_AUTH_MASTER`). Each worker
  process is handed only the key derived for the worker it runs:
  `derive_key(master, worker_id) = HMAC-SHA256(master, "orch-worker:" + worker_id)`.
- **The verifier derives the same key.** The runner derives the expected key from the
  worker id it dispatched to and checks the result's mac with it. Nothing shared is
  handed to a worker that another worker could use.
- **The result names its worker.** The worker echoes `worker_id` into the signed
  document, and the reader refuses a result naming a different worker even when its
  mac is valid for the worker that wrote it.
- **An explicit key still wins.** A worker entry that sets `auth_key_env` keeps its own
  key and does not use the master; that path is unchanged.
- **Revocation is per worker.** `revoked_workers` in the service config lists worker
  ids that keep their entry but are not registered: their keys buy them no work, and
  every other worker keeps running. Rotating one worker's key is a change of that
  worker's id or an explicit key of its own; rotating the master rotates all of them.
- **The key never reaches a task file.** The derived key is written into the worker's
  environment at dispatch and nowhere else: not into the spec, not into a result, not
  into a log.

## What the signature proves, and what it does not

The mac proves that whoever produced the document held the key derived for that
worker id, and that the document has not been altered since. It does not prove that
the worker executed the spec correctly, that its output is true, or that the worker
process itself was not tampered with. A worker with its own key can still sign a
wrong or dishonest result for its own id; it can no longer sign one as another worker.
Independent verification of the work therefore stays mandatory, and the digest of the
spec is what ties a result to the version of the work it was produced under.

## What the tests prove

`tests/test_p3_worker_identity.py`, 9 tests:

- each worker id derives a different key, the derivation is stable, and the derived
  key is not the master;
- one worker's key does not verify another worker's document;
- a worker holding its own key completes normally;
- a worker that signs with another worker's derived key is refused (`mac mismatch`);
- a worker that signs with its own key but names another worker is refused;
- the worker receives the derived key in its environment, and the spec file it is
  handed contains no key;
- a revoked worker is not registered and never runs, while the other worker on the
  same config still completes the task.

Run: `python3 -m unittest tests.test_p3_worker_identity` - 9 tests, all passing.
Full suite: 837 tests, 53 modules, 0 failures, 0 errors, 0 skipped.
