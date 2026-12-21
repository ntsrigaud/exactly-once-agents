# 0056: The Tip Check Ignores a Run Replaced in a Queue

**Date**: 2026-11-06
**Status**: Accepted — Amends [0054](./0054-integrator-verifies-the-sprint-tip-from-ci.md)

## Context

Template ADR 0054 made `scripts/tip_status.py` judge every Actions run of the tip's commit. A workflow whose `concurrency` block keeps one waiting run cancels that run when a newer event arrives: it ends `cancelled` with no jobs and ran nothing. `template-project-sync.yml` does this. Creating a branch at 6a63a80 queued run 42182670910, which a newer event replaced, and `tip_status.py dev` then reported FAILED on a green tip, so the Lead and the Integrator would stop (#561).

Maintainer decision (decision 20, M17 triage): such a run must not stop a green tip. Any non-gate run cancelled before it had a job looks the same as a replaced one, and the maintainer accepts that limit.

## Decision

1. **A run replaced in a queue is ignored.** `scripts/tip_status.py` names a run that concluded `cancelled` and whose job list is empty, and leaves it out before runs are grouped, so it never stands for an older run of its workflow and event that did not pass.
2. **No jobs comes from a complete jobs read.** The job list is read with `filter=all`, because the default filter holds only the latest attempt. Absent check runs prove nothing, because a run's check runs may appear after the check-run list is read. A failed, empty, malformed, or partial read is a `gh` error (exit 3).
3. **Never the Quality Gate.** A run of the workflow id of the branch's push runs stays judged on any event or branch. With no push run on the branch that id is unknown, so nothing is ignored.
4. **The limit travels with the verdict.** Each ignored run is named on its own line, and the final `PASSED` line states how many runs were ignored and names them. A citation of that line carries the limit: a non-gate run cancelled before any job may mean that workflow never ran on the tip.

## Alternatives Considered

| Alternative | Reason Not Chosen |
|---|---|
| Ignore every `cancelled` run | A run cancelled mid-job did run, and its failed job matters. |
| Ignore a run by workflow name | A display name changes with `run-name`, and the Quality Gate must never be dropped. |
| Judge no run without check runs | The check runs may appear after they were read, so their absence proves nothing. |

## Consequences

**Positive**:
- A concurrency queue no longer turns a green tip red, and the ignored run is named in the verdict.

**Negative / Trade-offs**:
- Any non-gate run cancelled before it had a job, by hand for example, looks the same as a replaced one, so it is ignored too, and that workflow then proves nothing about the tip. The Quality Gate keeps its own check, so this opens no false pass of the gate.
- A cancelled run on a branch with no push run yet still stops the check with exit 1, although it would be ignored once a push run exists. A false stop is the lesser failure.

## Validation

- `.agents/policy/tests/test_tip_status.py`: `ReplacedRunTest`, `ReplacedGateRunTest`, and `ReplacedRunReadTest` cover the rule, the gate exclusion, the read, and the `PASSED` line.

## References

- Issue #561; maintainer decision 20; template ADR 0054; `scripts/tip_status.py`.
