# P2 threat model addendum: spec identity, TOCTOU, secret leakage

Scope: review of P2 security at `1d02200`, plus the spec-identity work that
follows from it. Written 2026-12-10.

This addendum does not restate `docs/p2-threat-model.md`; it covers the five
points that were still open there: binding a spec to a digest, the TOCTOU
window between verification and execution, secret leakage through command and
verifier output, the risk table, and the tests that are still missing.

## Status of each control

| Control | Status | Where |
|---|---|---|
| Spec digest recorded at approval, compared at dispatch, at result, and before verification | implemented on `fix/p2-spec-digest-2026-12-10`, not in `main` until that branch merges | `orchestrator/specdigest.py`, `orchestrator/orchestrator.py` |
| Governing fields immutable after approval | implemented the same way: the first recorded digest is never overwritten | `Orchestrator._record_spec_digest` |
| Worker echoes the spec version it ran under | implemented; the result names its digest | `orchestrator/workerlib.py`, `orchestrator/workers.py` |
| Lease renewal scope (N-10 follow-up) | covered by tests, no code change needed | `tests/test_p2_audit_n10_extra.py` |
| Secret redaction of tracebacks and exceptions | **not implemented, not tested** | — |
| Resource limits (rlimit) for a worker | **not implemented** | — |

Nothing in this table is in `main` yet. Read the table as "what the branch
does", not "what the running system does".

## 1. Task spec identity

The orchestrator reads a task's spec twice: once to dispatch it and once to
verify the result. Before this work, nothing tied the two reads to the same
version, so a spec edited in between was executed and verified under terms
nobody approved, with no record that it happened.

The digest covers the fields that decide what a worker must do and what counts
as acceptable:

    acceptance, requires, depends_on, deadline, attempt_timeout,
    heartbeat_timeout, progress_timeout, max_attempts,
    on_verification_failure, max_verification_failures

Deliberately outside it: `task_id`, `priority`, `created_at`, `idem_key`,
`meta`. Changing one of those cannot invalidate a result, and a digest that
covered them would reject work for a scheduling change.

Canonicalization before hashing: sorted keys, no whitespace, UTF-8, integral
floats folded to ints (so 3 and 3.0 hash alike), tuples as lists. The digest is
SHA-256, lowercase hex.

Recorded once, at approval. `_record_spec_digest` never overwrites an existing
record: a later call cannot replace the approved digest with the digest of an
edited spec. That is what makes the approved version fixed rather than merely
observed.

## 2. TOCTOU between verification and execution

The window: dispatch reads the spec, the worker runs, verification reads the
spec again. If the spec changes inside that window, the two reads disagree.

Three checks close it:

1. **Dispatch.** A spec whose digest no longer matches the recorded one is not
   dispatched. The task is parked (`backoff_until = now + 3600`,
   `last_failure_kind = spec_digest_mismatch`) and an event is recorded, so a
   human sees it instead of a silent run.
2. **Result.** The worker echoes the digest it was handed; a result naming a
   different digest is rejected as `spec_digest_mismatch`. This is a permanent
   failure kind: retrying would execute the changed spec again.
3. **Before verification.** The verifier is not called at all when the spec no
   longer matches, so no result is verified under terms that did not produce it.

A task submitted before this check existed has no recorded digest. It has
nothing to compare against and is left alone rather than failed; the residual
gap is stated here so it is not mistaken for coverage.

## 3. Secret leakage

What exists: command output is bounded (`_tail`) and redacted through
`orchestrator/redact.py` before it is stored, and the same redaction covers
service logs (decision 11, recorded as partial).

What is not established: that a traceback or an exception message cannot carry
a secret. No test covers it, and `redact.py` was written for known secret
values, not for arbitrary exception text. Classified **not tested**.

## 4. Risk table

| Risk | Likelihood | Impact | Current control | Evidence | Remaining |
|---|---|---|---|---|---|
| Untrusted command from a spec | medium before, low after | critical | argv from a spec refused unless a registered verifier names it | `verification.py` L429-441, `test_p2_audit_e06` (4) | the registered verifier is itself fully trusted; no allowlist of programs |
| Worker inherits the operator's environment | low after the fix | high | `HOME` removed from the allowlist, set to the workdir | `workers.py` L34, L278, `test_p2_audit_n07` (2) | same uid, absolute paths still reachable |
| A slow verifier starves other leases | low | medium | `_LeaseKeeper` plus `_renew_other_leases` | `test_p2_audit_n10` (1), `test_p2_audit_n10_extra` (4) | none known |
| A malformed HTTP 200 stops the provider chain | low | medium | `MalformedModelOutput` walks to the next provider | `modelclient.py` L78, `test_p2_audit_malformed` (2) | no backoff, `Retry-After` not honoured |
| Total failure looks like a green workflow | low | high | `github_runner` exits 1 when every issue failed | `github_runner.py` L628-633, `test_p2_audit_alerting` (3) | no alert outside the workflow |
| Spec changed between approval and execution | medium | high | digest recorded, three checks (branch only) | `test_p2_spec_digest` (12) | legacy tasks have no recorded digest |
| Secret leaked through a traceback | medium | high | partial redaction | `redact.py` | not tested |
| Unbounded resource use by a worker | medium | medium | none | — | no rlimit; see P3 |

## 5. Tests

Existing: `test_p2_audit_n07` (2), `test_p2_audit_n10` (1),
`test_p2_audit_malformed` (2), `test_p2_audit_alerting` (3), `test_p2_audit_e06` (4).

Added on the spec-identity branch: `test_p2_spec_digest` (12: canonical form,
non-governing fields, store migration, and the three checks in a live
lifecycle), `test_p2_audit_n10_extra` (4: a local live attempt is renewed, an
attempt with no local context is not, an expired foreign lease is recovered by
the lease rules, and the original owner cannot resurrect a recovered lease).

Still missing: a test that a traceback cannot leak a secret; a test for the
legacy task with no recorded digest; a clean run from a fresh clone.

## 6. Open risks and known limits

- The digest protects the spec, not the worker. A worker that ignores its spec
  produces a result the verifier must still catch on its own terms.
- A registered verifier remains fully trusted. The digest says which spec ran;
  it does not say the verifier's command is safe.
- Parked tasks (`spec_digest_mismatch`) wait for a human. Nothing pages anyone.
- The branch is not `main`. Until it merges, none of this runs in production.

## 7. Current state vs proposed

Current state (`main` at `1d02200`): no spec identity, no digest, no
comparison at dispatch or verification.

Proposed and implemented on `fix/p2-spec-digest-2026-12-10`: the three checks,
the worker echo, the store column and its migration, and the tests above.
