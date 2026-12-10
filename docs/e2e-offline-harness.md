# The offline end-to-end harness

`tests/offline_harness.py` + `tests/test_e2e_offline.py`.

## What it is for

The rest of the suite checks one layer at a time: the store, the scheduler, the
verification engine, the service loop, the pipeline. Each of those can be green
while the join between them is broken, and the join is what a user actually
gets. This harness runs the join:

    service:  inbox file -> queue -> orchestrator -> worker -> verification -> result file
    pipeline: planner -> steps -> reviewer, every role a real orchestrator task

Only the model client is replaced. Everything below it is the production code
path: a real `Service`, a real `Orchestrator`, a real SQLite store, the real
verification engine, the real result export.

## The network is off, and that is enforced

`Offline()` replaces `socket.socket.connect`, `connect_ex`,
`socket.create_connection`, `getaddrinfo` and `gethostbyname` with functions that
record the attempt and raise `NetworkBlocked`. A test that runs a task inside the
block either finishes without a connection or fails.

That is the whole claim. The block covers the doors a client library actually
reaches for: a host is resolved through `getaddrinfo` and connected through
`connect`/`connect_ex`. It does not cover a socket that was created and connected
before the block, the datagram and raw paths (`sendto`, `sendmsg`), listening
(`bind`, `create_server`), or code holding its own reference to one of those
functions from before the block. Those are out of scope; a test that needs them
blocked has to do it itself.

Entering the block is atomic: if one entry point refuses to be replaced, the ones
already replaced are put back and the original error is re-raised. Leaving
restores everything it patched; if an entry cannot be put back it stays recorded
for a retry and the failure is raised as `NetworkNotRestored` rather than
swallowed.

`HarnessSelfTest` exists so the guard cannot rot into a no-op: it asserts that a
connection is blocked and recorded, that the block is lifted on exit, and that
pure computation records nothing.

## What the tests cover

Service path:

- a task runs from the inbox to the result file, and the audit trail carries the
  whole path (`submitted` through `completed`)
- a failing task retries to its bound, reports `verification_failed`, and still
  never opens a connection
- a secret in a model reply is scrubbed before it reaches the state database, its
  WAL, or the result file, and the stored answer shows the mask
- three tasks in one run all complete, in order, offline

Pipeline path:

- planner, two steps and an accepting reviewer complete, `verified` is true, and
  every step's output passed its own verifier
- a reviewer rejection and the retry it triggers complete, with both verdicts in
  the audit
- two rejections fail the run with `review_rejected` and `verified` false, offline

Provider boundary:

- with no key in the environment, `build_client` returns the mock client
- in `mock` mode a key sitting in the environment does not switch the client

## Running it

    python3 -m unittest tests.test_e2e_offline -v

It takes about two seconds and needs nothing installed beyond the standard
library. No key, no network, no clock waiting.

## Adding a scenario

Put the test in `tests/test_e2e_offline.py` and wrap the run in `Offline()`.
Assert on `net.attempts == []` in every scenario, including the failing ones: a
task that fails is still not allowed to reach for the network. Use the public
door (`Service.run`, `Pipeline.run`), not internal methods, or the test stops
covering the join it was written for.
