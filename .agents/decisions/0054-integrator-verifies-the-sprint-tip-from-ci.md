# 0054: The Integrator Verifies the Sprint Tip From CI

**Date**: 2026-11-06
**Status**: Accepted — Amends [0050](./0050-reviewer-local-gates-switch.md)
**Amended by**: [0056](./0056-ignore-a-run-replaced-in-a-queue-on-the-tip.md)

## Context

The Integrator verified a sprint by its own local gate runs and never looked at CI, and nothing required a green sprint tip before it started. In ntsrigaud/paddock Sprint 25 an Integrator round started while the tip's push gate was red and the sprint PR's gate still ran. The cause there was a flaky test, but the same path lets a real regression reach the changelog PR and the sprint PR (#540).

Template ADR 0050 made `reviewer_local_gates` a Reviewer switch, and the Integrator's runs repeat the CI run of the same commit in the same way.

Maintainer decision (M17 triage, 2026-11-05, [recorded on #540](https://github.com/ntsrigaud/skills/issues/540#issuecomment-6648765589)): accept the issue's scope, with the Integrator citing CI under `reviewer_local_gates: false` and running a gate locally otherwise, one Lead re-run for a known flake, and a stop on the second failure. `check_tip` in `scripts/agent_merge.py` accepts an older verified commit plus merges since, which is a different rule: the new check requires green on the exact `HEAD`, and may share the fetch but not the verdict.

## Decision

1. **A check of the exact tip.** `scripts/tip_status.py <branch>` passes only when the newest push run of the Quality Gate on the branch is on the commit the branch points at, it and its `Universal Quality Gate` job concluded `success`, and every other check run, Actions run, and commit status on that commit passed. No check runs yet, only skipped runs, a pull_request run alone, a stale run, a head that moves during the read, and a failed or partial read never pass. It uses the exit codes of `scripts/pr_wait.py`, and reuses the merge helper's reads and check identity by import (#541). A push entry is also judged per branch: a push of the same commit to another branch never supersedes one of this branch.
2. **A red tip stops in every mode.** A failing or pending tip stops the Integrator whatever `reviewer_local_gates` says: it opens neither the changelog PR nor the sprint PR. The Lead starts the Integrator only on a green tip, and after the changelog PR merges the Integrator waits for the new tip's push gate before the sprint PR, whose body cites that run.
3. **The switch reaches the Integrator (amends decisions 1 and 2 of template ADR 0050).** With `true`, the Integrator runs `lint_command`, `test_command`, and `coverage_command` as before. With `false`, it cites CI for one of those gates under that record's three conditions, the sprint's diff against its base standing in for the PR. The switch keeps its name.
4. **Read from the base (extends decision 3 of template ADR 0050).** The Integrator reads the switch from the sprint PR's base, so a sprint cannot turn it off for its own verification.
5. **Known flakes.** The stop report names the flaky test and its issue. The Lead re-runs the failed job once; a second failure stops the sprint until the flake is fixed or quarantined.

## Alternatives Considered

| Alternative | Reason Not Chosen |
|---|---|
| Reuse the verdict of `check_tip` | It passes an older verified commit, so a red or unrun tip could pass. |
| Read the rollup of a pull request, as `scripts/pr_wait.py` does | A sprint tip has no PR until the end, and the rollup holds no event. |
| Trust the workflow run's conclusion alone | A run concludes `success` although a job was skipped. |
| Rename the switch | Costs every project a migration for a name, while its meaning stays the same. |

## Consequences

**Positive**:
- A red push gate on the sprint tip now stops the sprint's closing, even when a local run happens to pass.
- With `false`, the Integrator no longer repeats suites CI already passed on the same commit.

**Negative / Trade-offs**:
- The Integrator waits for one more CI run after the changelog PR merges.
- A project that renames the `Universal Quality Gate` job never gets a green tip until the name matches.
- A red or pending run of the same commit on another branch blocks this tip too, although this branch is green. Every branch's entries are judged, so the check errs on the safe side; the block lasts until that run passes.

## Validation

- `.agents/policy/tests/test_tip_status.py`: failed, pending, stale, and green tips, and each false green above.
- `.agents/policy/tests/test_agent_definitions.py`: `integrator.md`, `agent-delivery` Sections 2, 7, and 9, `AGENTS.md`, and `CLAUDE.md` agree.
- `tests/test_shipped_files.py`: `README.md` agrees with them, and a fresh install ships `scripts/tip_status.py` as an executable.

## References

- Issues #540, #538, #541; `scripts/tip_status.py`; `.claude/agents/integrator.md` steps 3 and 6; `.agents/skills/agent-delivery/SKILL.md` Sections 2 and 7.
