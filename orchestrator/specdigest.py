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
# The task body is hashed as its own key, ahead of the governing fields above.
PAYLOAD = ("payload",)
# Fields outside the digest, listed so the exclusion is deliberate and testable.
NON_GOVERNING = ("task_id", "priority", "created_at", "idem_key", "meta", "spec_digest")

GOVERNING_REASON = "decides what the worker must do or what counts as acceptable"

# Why each excluded field is excluded, in the words of the module contract above.
# A field cannot leave the digest by being forgotten: every TaskSpec slot must
# appear in PAYLOAD, GOVERNING or NON_GOVERNING, and the test suite fails on a
# slot that appears in none of them (tests/test_p2_digest_field_classification.py).
NON_GOVERNING_REASONS = {
    "task_id": "names the row, not the work; the same spec submitted twice is the same spec",
    "priority": "orders the queue only; a different priority must not invalidate a result",
    "created_at": "submission bookkeeping, and the trusted clock for the legacy window",
    "idem_key": "deduplication handle, not a rule the worker runs under",
    "meta": "bookkeeping that must not reach the worker or any decision",
    "spec_digest": "the recorded digest itself; hashing it would be self-referential",
}


def classification():
    """Every field of a task spec, mapped to its role in the digest.

    Returns {field: (role, reason)}, role one of "payload", "governing" or
    "non_governing". This is the single place the question "does this field enter
    the digest?" is answered; the test suite checks it against the model itself.
    """
    out = {}
    for name in PAYLOAD:
        out[name] = ("payload", "the task body, hashed as the 'payload' key")
    for name in GOVERNING:
        out[name] = ("governing", GOVERNING_REASON)
    for name in NON_GOVERNING:
        out[name] = ("non_governing", NON_GOVERNING_REASONS[name])
    return out


def unclassified(field_names):
    """Fields with no stated role in the digest, sorted.

    Called with models.TaskSpec.__slots__ by the test suite: a field added to the
    model without a classification here comes back in this tuple and fails the
    suite, so a governing field cannot drop out of the digest by being forgotten.
    """
    return tuple(sorted(set(field_names) - set(classification())))

# How a task's spec identity came to be pinned. Kept on the task row so the two
# cases never blur in the store or in an audit query: a task pinned at approval
# has a digest that covers the whole time it existed, while a task pinned at
# first dispatch has a digest that covers only from that moment on.
STATUS_PINNED = "digest_pinned"
STATUS_LEGACY_UNVERIFIED = "legacy_unverified"
STATUS_LEGACY_PINNED = "digest_pinned_legacy_compat"


# Tasks submitted before spec identity existed have no recorded digest. Their digest
# is recorded at first dispatch, so the version is fixed from then on, and a worker
# that does not echo it is tolerated until COMPAT_UNTIL: a migration window, not a
# permanent exception. After that instant a result that cannot name its spec is refused.
#
# What the backfill proves, and what it does not: it pins the spec the orchestrator
# read at that dispatch. It cannot prove the spec was unchanged since submission,
# because nothing was recorded to compare against. A legacy task is therefore
# classified apart (STATUS_LEGACY_PINNED) and its backfill event says so; treating
# the pinned version as history would be a claim the data does not support.
CUTOVER = datetime.datetime(2026, 12, 10, tzinfo=datetime.timezone.utc)
COMPAT_DAYS = 30
COMPAT_UNTIL = CUTOVER + datetime.timedelta(days=COMPAT_DAYS)
# The closing instant, written out: 00:00:00 UTC on 2027-01-09, exclusive. An
# explicit UTC instant instead of a bare date, so no local timezone, DST rule or
# host locale can move the boundary, and no reader has to guess which end of the
# day was meant.
COMPAT_UNTIL_ISO = "2027-01-09T00:00:00Z"


def is_pre_cutover(created_at):
    """True for a task submitted before spec identity existed.

    `created_at` is the queue's own submission time: written once when the task is
    enqueued and not writable afterwards (store.TASK_FIELDS has no created_at, so
    update_task refuses it, and every spec-editing path goes through update_task).
    That makes it the trusted date for this comparison: no spec edit can move a
    task into or out of the window.
    """
    try:
        return float(created_at or 0) < CUTOVER.timestamp()
    except (TypeError, ValueError):
        return False


def compat_until(created_at):
    """Epoch seconds at which the window closes, exclusive.

    Deliberately independent of `created_at`: one fixed instant for every
    pre-cutover task. A task still in flight when the window closes is refused
    like any other, never handed a later deadline because it happens to be
    running: the window is a migration allowance, not a rolling one.
    """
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
        # Keys must already be strings. Coercing them would hash a spec that the
        # store cannot reproduce: JSON turns True into "true" while str() gives
        # "True", so the digest of the value read back would differ from the one
        # recorded. A governing field with a non-string key is refused instead.
        for k in v:
            if not isinstance(k, str):
                raise ValueError("non-string key in a governing field: %r" % (k,))
        return {k: _canon(x) for k, x in v.items()}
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
    """Canonical JSON: sorted keys, no whitespace, UTF-8, stable number forms.

    No default= fallback: a value the encoder cannot represent is refused, because
    a coerced representation (str(), repr()) is not what the store holds and the
    digest would stop identifying the spec that was approved.
    """
    return json.dumps(canonical(spec, payload), sort_keys=True, ensure_ascii=False,
                      separators=(",", ":")).encode("utf-8")


def digest(spec, payload):
    """SHA-256 of the canonical governing view, as lowercase hex."""
    return hashlib.sha256(canonical_bytes(spec, payload)).hexdigest()


def matches(recorded, spec, payload):
    """True only when a recorded digest exists and still describes this spec."""
    if not recorded:
        return False
    return recorded == digest(spec, payload)
