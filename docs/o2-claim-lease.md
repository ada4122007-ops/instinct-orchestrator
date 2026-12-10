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

`at=` is the instant the claim was made, and the run token is unique per process
(`GITHUB_RUN_ID` plus a random suffix). A run that wants an issue reads the comments,
and:

* a result marker (completed or failed) posted after a claim supersedes it;
* a claim older than `CLAIM_TTL_MINUTES` (20 by default) is ignored: the run that made
  it is presumed dead;
* of the live claims that remain, the oldest one owns the issue.

After posting its own claim the run reads the comments again and checks that it is
the oldest live claim. That closes the simultaneous-start race: both runs post, both
re-read, the older comment wins, the newer run skips.

## What was missing

The claim was written once and never touched again. Two holes followed:

1. **An issue that takes longer than the TTL loses its claim while it is still being
   worked on.** The next run reads the claim as expired and starts the same issue.
2. **Nothing checked ownership before publishing.** A run that had already lost its
   claim still posted its result and closed the issue.

## What this change does

* `_ClaimKeeper` refreshes each held claim by editing the same comment with a new
  `at=` every `ttl/3` (never less than 30 seconds, `CLAIM_RENEW_SECONDS` overrides).
  Editing keeps the comment's place in the order that decides ownership, so a
  refreshed claim is still the oldest one.
* A refresh that fails is not fatal by itself: the keeper records the issue and the
  claim is allowed to lapse. What refuses to write is the next check.
* `_publish` re-reads the comments and requires that this run still holds the claim.
  If it does not, the result is dropped, nothing is posted, and the issue is left
  untouched for the next run.

## The limit, stated plainly

This is a lease, not a lock. GitHub has no compare-and-set on a comment and no
transaction across "read the comments" and "write mine", so:

* two runs can both believe they hold the issue for the width of one round trip, and
  the one that loses finds out at publish time;
* a run that is paused for longer than the TTL and then resumes can publish if no
  other run claimed the issue in between: nobody else wanted it, so nothing
  contradicts, but the window exists;
* a refresh that fails silently for a whole TTL lets the claim lapse, which is the
  intended outcome (a dead run should not hold an issue), not an error.

A strict single-writer guarantee needs a fencing token or a lease store with
conditional writes, not comments. That is a larger change and is not made here.

## Tests

`tests/test_p2_o02_claim_lease.py`:

* a refreshed claim is still owned after the TTL, and an unrefreshed one is not;
* the refresh edits the same comment instead of adding another;
* a finished issue is not refreshed;
* a refresh that fails leaves the claim to lapse and the result unpublished;
* a run that lost the claim publishes nothing and leaves the issue open;
* the holder of a live claim still publishes and closes;
* a second run does not work on a claimed issue, and a finished issue is not answered
  twice.
