# 0050: A Project Can Let the Reviewer Rely on CI for the Full Gate Runs

**Date**: 2026-11-02
**Status**: Accepted
**Amended by**: [0054](./0054-integrator-verifies-the-sprint-tip-from-ci.md), [0057](./0057-the-lead-waits-for-ci-before-a-review.md)
**Amended**: 2026-12-22 (issues #1614, #1456): the Validation's update-report case is in `tests/test_install_report.py` (see the amendment below).

## Context

The Reviewer loop (`agent-delivery` Section 3, `.claude/agents/reviewer.md`) has the Reviewer run `lint_command`, `test_command`, and `coverage_command` itself on the PR's exact head, and also requires every CI check to pass on that head before it approves. On a project whose CI runs the same commands, the Reviewer's full runs repeat what the Quality Gate already proved on the same commit. Where the suites are long or need shared hardware (a GPU, a running service stack), the repeat costs the Reviewer's turns and time and can contend with the development stack on the same machine (#507).

The local runs are not only a repeat: CI runs the gates as the head's own `.agents/config.json` and `.github/` configure them, so a PR could change what CI runs; and some checks CI never runs, such as whether a test the PR adds fails on the base.

Maintainer decision (M16 triage, 2026-11-02, recorded on #507): add `reviewer_local_gates` to `.agents/config.json`, default `true` (today's behaviour). With `false`, the Reviewer skips the full local lint and test runs only when every check passed on the exact head and the project's CI runs the configured gates; it still runs the targeted checks CI does not (a new test fails on the base, `scripts/review_base.py`). The template itself keeps `true` for now. The figures in the issue are unmeasured and are not part of this rationale.

## Decision

1. **A switch.** `.agents/config.json → reviewer_local_gates`, a boolean, default `true`. Absent means `true`. `true` keeps the Reviewer's full local runs of the configured lint, test, and coverage commands on every head it approves. The template repository keeps `true`.
2. **What `false` skips.** The Reviewer skips the full local run of one of those gates only when all of these hold; otherwise it runs it:
   - every check passed on the exact head it reviews (it never approves otherwise, whatever the switch);
   - CI ran that gate on that head (the Quality Gate runs each configured command, and reports a gate with no command as skipped);
   - the PR changes neither that command in `.agents/config.json` nor any file under `.github/`, so the head cannot change what CI ran.

   The verdict names the passing checks as that gate's evidence.
3. **Read from the base.** The Reviewer reads the switch from the base branch (`git show origin/<base>:.agents/config.json`), never from the head it reviews, so a PR cannot turn it off for its own review, as with the project overlay (template ADR 0015) and the base-check helper (template ADR 0026).
4. **What `false` keeps.** The Reviewer still runs the targeted checks CI does not run: whether a test the PR adds fails on the base (the base's copy of `scripts/review_base.py`), and the gates the delta of a re-review affects. Everything else in the loop is unchanged: the CI check on the exact head, the verdict format, and the merge helper's gates.
5. **Installer.** `scripts/install.sh` writes `true` when the key is absent, keeps a configured boolean, and refuses any other value before its first write. `--update` reports the key as new since 0.23.0 with its default (`scripts/install_migrations.json`).

## Alternatives Considered

| Alternative | Reason Not Chosen |
|---|---|
| Default `false` | Changes every project's review without the maintainer choosing it, and drops the check against a head that changed what CI runs. |
| Read the switch from the head | The PR under review could turn off its own local gates. |
| Skip every local check when CI is green | Loses the checks CI never runs, such as a new test failing on the base. |
| Keep the full local runs always | Repeats CI's work on the same commit where the project's CI already runs the configured gates. |

## Consequences

**Positive**:
- A project with a CI that runs its gates can stop the Reviewer from repeating long or hardware-bound suites on a head CI already passed.
- The default keeps today's review unchanged, so no project changes behaviour on update.

**Negative / Trade-offs**:
- With `false`, a gate's evidence is CI's run, not the Reviewer's: a defect CI's environment hides is no longer caught by a second environment.
- The Reviewer reads one more file from the base on every review.

## Validation

- `tests/test_install_answers.py`: the template config and a fresh install hold `true`; a configured boolean survives an update; a non-boolean stops the installer with no file changed.
- `tests/test_install_update.py`: an update of a 0.22.0 project lacking the key reports `reviewer_local_gates = true` with this record and writes it.
- `.agents/policy/tests/test_agent_definitions.py`: `reviewer.md` and `agent-delivery` Section 3 name the switch, read it from the base, cite this record, and keep the base check.

## References

- Issue #507; `.agents/skills/agent-delivery/SKILL.md` Section 3; `.claude/agents/reviewer.md` steps 4 and Re-review After a Verdict; `scripts/install.sh`; `scripts/install_migrations.json`.

## Amendment: The Validation Names the Test File as It Is (2026-12-22, issues #1614, #1456)

Sprint 80 split the installer tests by subject (#1354, PR #1450), and the update-report cases moved to `tests/test_install_report.py` (`UpdateReportTest`). The second Validation item reads with that path: `tests/test_install_report.py` (`UpdateReportTest`), not `tests/test_install_update.py`, checks that an update of a 0.22.0 project lacking the key reports `reviewer_local_gates = true` with this record and writes it. The decision is unchanged.
