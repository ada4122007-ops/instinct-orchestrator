# P6: secrets in a traceback

## The path that was open

The service already scrubbed what it wrote itself: the task file, the rejection reason,
the status heartbeat, and the error text it reports. What it did not cover was the
attempt record the orchestrator stores, and that record carries free text a worker
produces:

- the failure `error`, which for a crash is the worker's own message,
- `evidence.stderr_tail`, the last 4000 bytes of the worker's stderr, which for a Python
  crash is a traceback,
- a verifier's `evidence` and `reasons`.

A traceback can quote an environment value, a header, a repr of a client built with a key.
The store is durable, so a secret there outlives the run that leaked it.

## The fix

`Orchestrator` takes an optional `scrub` callable. When the service knows the operator's
secret values it passes one in (`Service._scrub_value`, which is `redact.text` for strings
and `redact.walk` for JSON-shaped values). Every string that leaves the module for the
store goes through `Orchestrator._clean` first: the execution-finished state and event,
the failure error and evidence, the completion payload, and the verification events.

Two properties are deliberate:

- **The hook is opt-in.** A bare `Orchestrator` has `scrub=None` and behaves exactly as
  before, so tests and embedders are unaffected. The service is where secrets are known,
  so the service is where the scrubber is attached, and a test asserts both the wired and
  the unwired behaviour.
- **A scrubber that raises cannot fail a task, and cannot leak either.** Two rules pull in
  opposite directions here and both are kept: losing a task because redaction broke is a
  worse outcome than the leak it was trying to prevent, and continuing to record raw text
  after a failed scrub stores exactly the secret the scrubber exists to remove. So the
  task carries on and the content is withheld: `_clean` catches the exception and replaces
  that value with `WITHHELD_REDACTION_FAILED` ("[withheld: redaction failed]"), a fixed
  string that cannot contain the input. A container falls back to scrubbing each leaf, so
  one unscrubbable value costs that value and not the whole record. Mapping keys are scrubbed
  as well as values, because a key can carry a secret too. `Orchestrator.redact_failures`
  counts what was withheld, which is a diagnostic that carries none of the content.
- **The broken scrubber's own words are never stored.** An exception raised while scrubbing
  can quote the value it failed on, so nothing about that exception reaches the record: not
  its message, not a traceback, not the input. Only the fixed marker and the counter do.

## What the tests check

`tests/test_p6_secret_leaks.py`:

- a crash whose message and stderr tail both carry a key: after the tick, the raw SQLite
  bytes (database plus WAL) contain neither secret, while the event log still shows the
  mask, so the record says something was removed;
- the same crash on an orchestrator with no scrubber: the secret is still there, which is
  the pre-existing behaviour kept on purpose;
- a successful result that echoes a secret: scrubbed too;
- a scrubber that raises: the task still fails as `failed_terminal`, never `internal_error`;
- the same, checked against the raw SQLite bytes: the withheld marker is in the record and
  the secret is nowhere in the database or the WAL, and `redact_failures` counted it;
- one unscrubbable value among safe ones: the safe part of the record survives and only
  the value that could not be scrubbed is withheld;
- a scrubber whose exception message quotes the secret: neither the secret nor the
  exception's own words reach the database;
- a secret hidden in a mapping key and in a list three levels down: withheld as well;
- a full run that touches the failure, completion and verification paths: no event in the
  store holds the secret;
- after `PRAGMA wal_checkpoint(FULL)` and a fresh `Orchestrator` reopen: the secret is still
  absent from the database bytes and from the events read back;
- the `redact` helpers themselves: a traceback string, nested dict and keys, a lookalike
  value that must not be mangled, and a value below `MIN_SECRET_LEN` that is not treated
  as a secret at all.

## What is still not scrubbed

- **The worker's own log files** under the run's work directory (`stdout.log`,
  `stderr.log`). They are capped and, with `keep_artifacts` off, they go with the
  directory; an operator who keeps artifacts is explicitly keeping raw output. The copy
  that reaches the store is scrubbed.
- **Anything a worker writes outside its result**: a file it creates itself, a commit, a
  message it sends. The worker's environment is allowlisted, which is the control for
  that, not this scrubber.
- **Values shorter than `MIN_SECRET_LEN` (6)** are not scrubbed, by design: short strings
  would match ordinary text. A secret that short is a configuration problem, not a
  redaction one.
