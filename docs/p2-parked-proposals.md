# Parked fixes: four defects found in the P2 audit

Status: closed. Four defects were found, fixed and tested, then parked on
2026-12-03 because the branch in flight was scoped to E-06 and the verification
gate. All four were merged the same day in `716606b` ("Merge
fix/p2-audit-2026-12-03: P2 audit fixes, approved 2026-12-03"), each with the
failing-first test that proves it, and main has carried them since. The file keeps
its original name so the parking decision stays findable in the history; nothing
in it is still pending.

## 1. N-07: a worker inherits the operator's HOME

Defect: `DEFAULT_ENV_ALLOW` in `orchestrator/workers.py` passed `HOME` through, so
every worker could read the operator's `~/.ssh`, `~/.gitconfig`, `~/.config/gh` and
anything else in the real home.

Test: `tests/test_p2_audit_n07.py` (2 tests). One plants a file in the real HOME and
shows the worker reads it through `~`.

Why it matters: a worker runs as the same user as the orchestrator. Handing it the
operator's home turns any task payload that can influence a worker into read access
to the operator's credentials.

Fix: drop `HOME` from the allowlist and give the worker its own workdir as `HOME`,
so tools that need one still work. About 16 lines in `workers.py`.

Status: merged in `716606b` (`97dc840`); `tests/test_p2_audit_n07.py` is in the repo
and runs in CI.

## 2. N-10: a slow verifier starves other attempts' leases

Defect: verification runs inside the tick, so while a command verifier runs, `_poll`
cannot renew any other attempt's lease. With `lease_seconds=30` and a 30s verifier,
the next recovery pass abandons attempts whose worker never stopped, and a late
renewal is refused because the lease already lapsed.

Test: `tests/test_p2_audit_n10.py` (1 test) and the lease-scope cases added with it
in `tests/test_p2_audit_n10_extra.py`.

Why it matters: a slow but correct verifier silently destroys other in-flight work.

Fix (the smaller option, approved over the prescribed refactor): the lease keeper
that already holds the verifying attempt's lease renews every other live attempt
while the block runs. About 36 lines in `orchestrator.py`. Moving verification out
of the tick is the larger alternative and is still not done.

Status: merged in `716606b` (`1c43d9d`).

## 3. Malformed HTTP 200 ends the whole provider chain

Defect: `_walkable()` said "bad output never walks", so a provider answering 200
with an error body, an empty completion or a non-JSON page stopped the chain and
every other provider went unused.

Test: `tests/test_p2_audit_malformed.py` (2 tests).

Why it matters: one broken provider (a gateway returning an HTML error page) takes
down the fallback that exists to survive exactly that.

Fix: `MalformedModelOutput` walks. Auth and bad request still do not. About 9 lines
in `modelclient.py`, plus the old `test_stage7` test that asserted "does not walk"
becomes "walks to the next provider".

Status: merged in `716606b` (`811b511`).

## 4. A run where every issue failed is green

Defect: the runner returns 0 whenever publishing did not error, so a total outage
(no model reachable, every provider rejecting the key) showed as a green workflow
and nobody was alerted.

Test: `tests/test_p2_audit_alerting.py` (3 tests).

Why it matters: silence is indistinguishable from success. The only signal a
scheduled outage produces is the workflow colour.

Fix: a run that processed issues and answered none exits 1 and logs
`all N issue(s) processed this run failed`. Partial success stays green. About 11
lines in `github_runner.py`, plus five existing assertions that expected 0 on a
total failure.

Status: merged in `716606b` (`c2c524b`). Not covered by this fix, and still open:
the runner does not honour `Retry-After`. The model client does (`modelclient.py`,
P5); the runner's own issue loop does not.
