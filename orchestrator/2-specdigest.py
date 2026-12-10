"""Identity of a task spec: one digest over the fields that govern a task.

The orchestrator reads a task's spec twice - once when it dispatches it and
once when it verifies the result - and nothing used to tie those two reads to
the same version. A spec edited between approval and execution would be
executed and verified under different rules with no trace.

This module computes one digest over the fields that decide what a worker must
do and what counts as acceptable. Fields that only affect scheduling
(priority, created_at) or bookkeeping (task_id, idem_key, meta) are
deliberately outside it: changing one of those must not invalidate a result.
"""
import datetime
import hashlib
import json
import math

# Fields that decide what the worker must do or what counts as acceptable.
GOVERNING = ("acceptance", "requires", "depends_on", "deadline", "attempt_timeout",
             "heartbeat_timeout", "progress_timeout", "max_attempts",
             "on_verification_failure", "max_verification_failures")
# Fields outside the digest, listed so the exclusion is deliberate and testable.
NON_GOVERNING = ("task_id", "priority", "created_at", "idem_key", "meta")


# Tasks submitted before spec identity existed have no recorded digest. Their digest
# is recorded at first dispatch, so the version is fixed from then on, and a worker
# that does not echo it is tolerated until COMPAT_UNTIL: a migration window, not a
# permanent exception. After that date a result that cannot name its spec is refused.
CUTOVER = datetime.datetime(2026, 12, 10, tzinfo=datetime.timezone.utc)
COMPAT_DAYS = 30
COMPAT_UNTIL = CUTOVER + datetime.timedelta(days=COMPAT_DAYS)


def is_pre_cutover(created_at):
    """True for a task submitted before spec identity existed."""
    try:
        return float(created_at or 0) < CUTOVER.timestamp()
    except (TypeError, ValueError):
        return False


def compat_until(created_at):
    """Epoch seconds until which a pre-cutover task may finish without an echo."""
    return COMPAT_UNTIL.timestamp()


def _canon(v):
    """Canonicalize values before hashing: integral floats become ints so that
    3 and 3.0 hash the same, dict keys become strings, and tuples become lists."""
    if isinstance(v, bool):
        return v
    if isinstance(v, float):
        if not math.isfinite(v):
            # NaN and the infinities have no stable JSON form, and two NaN values
            # never compare equal: a spec carrying one cannot be hashed meaningfully.
            raise ValueError("non-finite number in a governing field")
        return int(v) if v.is_integer() else v
    if isinstance(v, dict):
        return {str(k): _canon(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_canon(x) for x in v]
    return v


def canonical(spec, payload):
    """The governing view of a task: its payload plus the fields in GOVERNING."""
    doc = {"payload": _canon(payload)}
    for name in GOVERNING:
        doc[name] = _canon(getattr(spec, name, None))
    return doc


def canonical_bytes(spec, payload):
    """Canonical JSON: sorted keys, no whitespace, UTF-8, stable number forms."""
    return json.dumps(canonical(spec, payload), sort_keys=True, ensure_ascii=False,
                      separators=(",", ":"), default=str).encode("utf-8")


def digest(spec, payload):
    """SHA-256 of the canonical governing view, as lowercase hex."""
    return hashlib.sha256(canonical_bytes(spec, payload)).hexdigest()


def matches(recorded, spec, payload):
    """True only when a recorded digest exists and still describes this spec."""
    if not recorded:
        return False
    return recorded == digest(spec, payload)
