# Resource limits for worker processes

A worker is untrusted code from the orchestrator's side: it can spin, allocate, or
write until the disk fills. These limits bound that, per worker, and they are off
unless configured so an existing deployment keeps its current behaviour.

## What a worker can be limited to

| name | rlimit | what it stops |
| --- | --- | --- |
| `cpu_seconds` | `RLIMIT_CPU` | a worker that never finishes computing |
| `address_space_bytes` | `RLIMIT_AS` | a worker that allocates until the host swaps or dies |
| `file_bytes` | `RLIMIT_FSIZE` | a worker that writes a file until the disk is full |
| `open_files` | `RLIMIT_NOFILE` | a worker that leaks file descriptors |
| `core_bytes` | `RLIMIT_CORE` | a worker crash leaving a large core file behind |

Configured per worker entry in `extra_workers`, for example:

```
{"id": "cli-1", "capabilities": ["cli"], "command": [...],
 "limits": {"cpu_seconds": 60, "address_space_bytes": 1073741824, "file_bytes": 104857600}}
```

An unknown limit name, a non-integer, or a value of zero or less is refused at
start-up. A typo that silently did nothing would leave a worker unlimited while the
config read as if it were limited.

## Where the limit is applied

Between `fork` and `exec`, in the child, before the worker's own code runs. Nothing
the worker does afterwards escapes the limit, and the parent's own limits are
untouched. The mechanism is `preexec_fn`, so it is POSIX-only; on a platform without
`resource`, configuring a limit raises at start-up rather than pretending.

## What a limited worker's failure looks like

Hitting a limit ends the process the way the limit says: `SIGXCPU` or `SIGKILL` for
CPU, `MemoryError` for address space, `SIGXFSZ` for file size. The attempt fails with
the worker's own report, not with a signature error.

That last point needed a fix found while building this: a worker's failure report used
to be written unsigned, so a signed worker's own error came back to the orchestrator as
`result mac mismatch` - and, worse, the real failure kind was lost, turning a retryable
worker error into a permanent one. `write_error` now carries the same identity fields
and the same mac as a result, so the error and its kind survive.

## Tests

`tests/test_p4_worker_limits.py`, 10 tests: unknown and invalid limits refused; no
limits means no limits; a worker without limits still completes; a memory hog, a CPU
spinner and an unbounded writer are each stopped; a limit applies to one worker while
another on the same service keeps running; a worker's own failure keeps its message and
kind; and hitting the memory limit reports `MemoryError` rather than a signature error.

## Two things these limits are not

**They are not a sandbox.** A worker with limits is still a process with the operator's
filesystem permissions and network access. Limits bound how much it can consume; they do
not confine what it can reach. Isolation is a different mechanism and is not claimed
here.

**They do not fail the same way.** Exceeding `cpu_seconds` ends the process with a
signal (`SIGXCPU`, then `SIGKILL` at the hard limit). Exceeding `address_space_bytes`
usually surfaces inside the worker as a `MemoryError` before the kernel has to kill
anything, and exceeding `file_bytes` raises `SIGXFSZ` on the write that crosses the
line. The attempt fails either way and the worker's own report is what is read, but the
classification of *how* it failed differs by limit, and the tests pin each case rather
than assuming one signal for all of them.
