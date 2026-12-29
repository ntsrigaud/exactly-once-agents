# 0078: Reviews and Skill Behaviour Are Measured by Opt-In Evals Built From Real Escapes

**Date**: 2026-12-27
**Status**: Accepted (2026-12-25, #1836, maintainer approval of the M33 plan)

## Context

The template states how a pull request is reviewed (`agent-delivery` Section 3) and how the gates run (`quality-assessment`), and nothing about how the review itself, or a skill's effect on what an agent does, is measured. The M33 audit (2026-12-25) found defects and overclaims that passed ticket review: PR #1805, then #1819; PR #1787, then #1792; three of five changelog PRs needed further rounds for overclaims. About 33 test modules pin the wording of skills and role definitions, and none measures whether a Reviewer finds a known defect or whether a wording changes behaviour. The one model eval, `tests/eval_skill_triggers.py` (#755, #877), asks a model which skills it would load, in one completion: it measures selection, not behaviour.

Sprint 107 adds two opt-in harnesses: the reviewer calibration eval, `tests/eval_reviewer_calibration.py` (ticket 107.1, #1833, with its cases under `tests/evals/reviewer/` from ticket 107.2, #1834), and the behaviour eval, `tests/eval_behaviour.py` (ticket 107.3, #1835, with its tasks under `tests/evals/behaviour/`); both share the runner `tests/eval_runner.py` of ticket 107.1. Ticket 107.5 (#1837) runs the first reviewer baseline and decides review staffing from it. A harness without a stated method gives numbers nobody can compare: two runs on different cases, models or definitions cannot tell a change in the Reviewer from noise.

The maintainer approved on 2026-12-25, when Sprint 107 was planned from the audit, that evals are opt-in and out of CI, and that a second reviewer or a stronger model is decided from the Sprint 107 benchmark, not before. This record states the method every run follows (#1836).

## Decision

1. **What is measured.** For the Reviewer: recall on seeded defects (a seeded case answered `CHANGES` with the defect named), the false-approve rate (a seeded case answered `APPROVE`), the false-`CHANGES` rate on clean cases, and consistency across trials, pass^k (the share of cases whose every trial passed); turns and tokens are recorded as the cost. For a skill or a role definition: the pass rate of scripted behaviour assertions on the same tasks, against a baseline arm without the change.
2. **Cases.** A case comes from a real failure or a real review of this repository, never an invented defect, and carries a reference outcome the maintainer confirmed: the expected verdict and, for a seeded case, the defect's file and criterion or class. The set includes clean cases that must be approved. Cases form two sets: a capability set (what a Reviewer approved and was later reported) and a regression set (what a Reviewer caught or rightly approved). The first set holds at least 16 cases and grows with each reported escape toward 20 to 50. A clean case means no escape was reported when it was written, not a proof of no defect. A case whose reference the maintainer has not confirmed is not counted in a recorded run.
3. **Graders.** Code graders come first: the verdict line is present and well formed, the verdict equals the reference, the defect's file and criterion are named, the criterion table answers every criterion, and the turns and tokens are recorded. A model grader is used only where a code grader cannot decide, is named per case, and is never the only grader of a recorded decision. None ships in Sprint 107; a later ticket may add one for a case whose reference no code grader can check, naming the case, the grader's model and its prompt, and its result is recorded beside the code graders' results.
4. **Trials.** Each case runs at least 3 trials, each from a new scratch clone outside the repository with no GitHub credential. A trial that did not finish, or posted no verdict, is a failed trial, named in the results and never dropped.
5. **Comparison.** Every results file records the runtime, the requested and the reported model, the effort, and the SHA-256 of the role definition and of each section the role loads, with a hash of the case set. A change is reported as the paired difference per case and overall on the same case set; two results files on different case sets are not compared.
6. **When a run is required.** Before merging a change to a role definition (`.claude/agents/reviewer.md` first) or to a section a role loads by the `AGENTS.md` Section 2 routing table. The Lead runs it, with the maintainer's go, since it costs model calls, and quotes the results in the PR. No hook, CI check or merge-helper rule enforces this: it rests on the Lead and the Reviewer of that PR.
7. **Where results live.** A recorded run, one the PR of a role or section change or a staffing decision cites, is a committed JSON file under `tests/evals/results/`. Any other run writes where `--out` says, outside the repository.
8. **Cost bound.** A harness refuses a live run that plans more runs than `--max-runs` unless the caller raises it, and the PR of a recorded run states the number of runs made and the token total.
9. **Opt-in.** No eval runs in CI, in a configured gate (`lint_command`, `test_command`), or without a configured runtime and model (`--runtime`, `--model`). The harnesses' tests use recorded or fake runs only and make no model call.

## Alternatives Considered

| Alternative | Reason Not Chosen |
|---|---|
| Evals in CI on every PR | Each Reviewer run is a headless agent run with model calls: 16 cases at 3 trials is 48 runs per PR, a cost and a wait no ticket PR can carry, on a runner that would need a model credential; and a nondeterministic gate fails PRs on noise. A run is required only for the changes that can move the numbers (decision 6). |
| A model grader as the first grader | A model grader is itself a model that can be wrong and drift with its version, so a recall number graded by it measures two models at once. The verdict line, the reference verdict, the named file and the criterion table are decidable by code, cheaply and identically on every run. |
| One trial per case | A Reviewer run is nondeterministic: one trial cannot tell a case the Reviewer always catches from one it catches by chance, and gives no consistency (pass^k). Three trials is the floor that shows a split. |
| Synthetic defects instead of real escapes | An invented defect measures what its author thought a Reviewer misses; the escapes of PRs #1787, #1805 and #1821 are what this Reviewer did miss, with a reference the maintainer can confirm from what happened. Real cases also bring the real ticket and PR text the Reviewer reads. |
| Run the eval on every skill or documentation change | Most skill sections are loaded by no role before acting; a run is required where the routing table puts a section in front of a role, which is where a wording change can change a verdict. |

## Consequences

**Positive**:
- A change to the Reviewer, its model or its sections is judged by recall and false-approve numbers on the same cases, as a paired difference, not by anecdote.
- Every results file carries the identity fields, so a later run is comparable with the last one or refused as not comparable.
- The staffing decision of ticket 107.5 rests on a stated method instead of a method chosen after the numbers.

**Negative / Trade-offs**:
- Nothing enforces decision 6: a role or section change can merge without a run when the Lead and the Reviewer miss it.
- A recorded run costs model calls and the maintainer's go; small wording changes to a loaded section pay that cost too.
- 16 cases are few: one case moves recall by about 6 points, so a small difference is not a decision.
- A capability reference is a judgement (whether the later report was in the scope of the approved PR), which rests on the maintainer's confirmation.

## Validation

`.agents/policy/tests/test_eval_methodology.py` pins this record's index row, its `**Status**:` line and the `quality-assessment` line that points to it. The method holds when the ticket 107.5 baseline produces a results file with every identity field under `tests/evals/results/`, its candidates compare against it as paired differences on one case set hash, and each later escape becomes a case. It is reopened when two runs of the same definition, model and case set differ by more than the difference a change is judged by, which would call for more trials or more cases.

## References

- Issues #1836 (this record), #1833, #1834, #1835, #1837 (tickets 107.1, 107.2, 107.3, 107.5), #966, #755, #877.
- `quality-assessment` (the pointer), `agent-delivery` Section 3 (the review the eval measures).
