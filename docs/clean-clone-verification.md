# Clean-clone and scheduled-run verification

Recorded December 10, 2026 for `27b334f885310455d81ff209ed4d9d4fc91e2d46` (merge of #23).

| Check | Result | Evidence |
| --- | --- | --- |
| Full main CI | Passed | [GitHub Actions tests #444](https://github.com/ada4122007-ops/instinct-orchestrator/actions/runs/48613173954) |
| Clean clone outside CI | 16 offline end-to-end and harness tests passed | Fresh public clone of `main`, checked that HEAD matched the commit above and the working tree was clean; Linux x86-64, Python 3.10.12, empty inherited environment for the test command |
| First observed post-merge scheduled run | GitHub reported success on the same commit | [GitHub Actions answer-issues #193](https://github.com/ada4122007-ops/instinct-orchestrator/actions/runs/48618656973) |

To reproduce the clean-clone check:

```sh
git clone --branch main --single-branch https://github.com/ada4122007-ops/instinct-orchestrator.git
cd instinct-orchestrator
git checkout --detach 27b334f885310455d81ff209ed4d9d4fc91e2d46
git status --porcelain
env -i PATH=/usr/bin:/bin HOME=/tmp PYTHONDONTWRITEBYTECODE=1 \
  python3 -m unittest discover -s tests -p 'test_e2e_offline.py' -v
```

`git status --porcelain` should print nothing. The clean-clone check used the mock provider and exercised the real service, orchestrator, store, pipeline and local result paths. See [the harness limits](e2e-offline-harness.md). The full suite result is from CI, not from this separate clone.

The scheduled result confirms the normal GitHub workflow completed, not that it found a task, renewed a real claim, or published an answer. It does not establish provider or host uptime, external alerting, OS isolation, or live integration with systemd, Mission Control, or the ChatGPT channel. The local clean-clone test did not trigger GitHub Actions. The run linked above was triggered separately by the normal GitHub schedule.
