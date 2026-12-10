# O-02: the claim on an issue is a lease, and a lease has to be renewed

The scheduled runner can be started twice on the same repository: a cron tick that
overlaps a slow previous run, a manual dispatch next to the schedule, or a re-run of
a failed workflow. Two runs answering one issue produce two comments, two attempts
counted against `max_runs`, and sometimes two contradictory answers.

## What the guard is

A claim comment on the issue, written before any work:

```
<!-- orchestrator-claim:v1 issue=12 run=48588781343-9f3c1a2b at=1796919893 -->
```

`at=` is the instant the claim was made or last renewed, and the run token is unique per process
(`GITHUB_RUN_ID` plus a random suffix). A run that wants an issue reads the comments,
and:

* a result marker (completed or failed) posted after a claim supersedes it;
* a claim older than `CLAIM_TTL_MINUTES` (20 by default) is ignored: the run that made
  it is presumed dead;
* of the live claims that remain, the oldest one owns the issue.

After posting its own claim the run reads the comments again and checks that it is
the oldest live claim. When both comments are visible on re-read, the older live comment wins and the other run skips.

## What was missing

The claim was written once and never touched again. Two holes followed:

1. **An issue that takes longer than the TTL loses its claim while it is still being
   worked on.** The next run reads the claim as expired and starts the same issue.
2. **Nothing checked ownership before publishing.** A run that had already lost its
   claim still posted its result and closed the issue.

## What this change does

* `_ClaimKeeper` refreshes each held claim by editing the same comment with a new
  `at=` every `ttl/3` (minimum default of 30 seconds); `CLAIM_RENEW_SECONDS` overrides
  the default but is capped at half the TTL.
  Editing keeps the comment's place in the order that decides ownership, so a
  refreshed claim is still the oldest one.
* Before each refresh the keeper reads the exact claim again and refuses to renew
  an expired or lost claim. A failed or late renewal blocks publishing for that
  issue for the rest of this run, even if the original timestamp is still live.
* `_publish` re-reads the comments and requires that this run still holds the claim.
  If it does not, the result is dropped, nothing is posted, and the issue is left
  untouched for the next run.

## The limit, stated plainly

This is a lease, not a lock. GitHub has no compare-and-set on a comment and no
transaction across "read the comments" and "write mine", so:

* The local gate orders refreshes and publishing within the same process. Ownership
  can still change on GitHub between the final read and write. A delayed remote
  acknowledgement is treated as a failure, not proof the renewal landed in time.

The existing `answer-issues` Actions workflow also places its jobs in one concurrency
group. The comment lease is a separate guard for overlapping runner invocations.

A strict single-writer guarantee needs a fencing token or a lease store with
conditional writes, not comments. That is a larger change and is not made here.

## Tests

`tests/test_p2_o02_claim_lease.py`:

* a refreshed claim is still owned after the TTL, and an unrefreshed one is not;
* the refresh edits the same comment instead of adding another;
* a finished issue is not refreshed;
* a failed refresh blocks publishing even before the TTL expires;
* an expired claim is not revived;
* a run that lost the claim publishes nothing and leaves the issue open;
* the holder of a live claim still publishes and closes;
* two full runs overlap against the fake API; only one posts. A finished issue is
  not answered twice.
