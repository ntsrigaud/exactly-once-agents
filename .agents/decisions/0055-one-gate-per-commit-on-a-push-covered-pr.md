# 0055: A Pull Request From a Push-Covered Branch Takes Its Gate From the Push Run

**Date**: 2026-11-06
**Status**: Accepted

## Context

`ci.yml` runs on pushes to `main`, `dev`, and `feat/sprint-*` and on every pull request. A PR whose head is one of those branches got two complete Quality Gates on each commit, one per event, both reporting the required `Universal Quality Gate`. The push trigger on sprint branches has to stay: the merge helper's gate `tip` (template ADR 0008) and `scripts/tip_status.py` (template ADR 0054) read a push run, and no pull request event follows a ticket merge. The two events never share a `concurrency` group, so neither cancels the other. Found downstream on a release PR: on a self-hosted runner with a serial queue, every sprint or release PR doubled its queue time (#542).

GitHub documents that a job skipped by `if` reports success, but not which of two same-named checks wins, so the skipped entry might have turned a red tip green. The design therefore waited for a live test: the [test result on #542](https://github.com/ntsrigaud/skills/issues/542#issuecomment-6679988419) records the four cases, a control, and their merge states.

Maintainer decision (2026-11-06, decisions 18 and 19, [recorded on #542](https://github.com/ntsrigaud/skills/issues/542#issuecomment-6680099662)): accept the issue's design for Sprint 32, with a test keeping the condition and the push filter in step, and this record of the lost merge-result test and of the limit on `dev` and `main`.

The review of the first implementation found that the condition is wider than the push filter: `startsWith` crosses `/`, and GitHub ignores case when an expression compares strings. A head can therefore be skipped with no push run behind it. Its gate then has only skipped entries, which GitHub documents as success. In a test harness, `scripts/agent_merge.py` merged `feat/sprint-1-a/b` into `proto/<name>` on such a gate. Maintainer decision 22 (2026-11-06, [recorded on #542](https://github.com/ntsrigaud/skills/issues/542#issuecomment-6680882780)): the condition stays as tested, and the gap closes in three layers, in this same change.

## Decision

1. **Skip the duplicate.** The `settings` job carries a job-level `if:` that is false on a `pull_request` event whose head is in this repository and on `main`, `dev`, or a `feat/sprint-` branch. Every other job needs `settings`, so it is skipped too, and the check still appears under its name, as a skipped job. Forks and all other PRs keep their `pull_request` run; pushes are unchanged.
2. **The push run is the gate of such a PR.** Why that is safe rests on the test result, by reference: GitHub keeps both same-named entries, both required, and requires all of them to pass. The skip counts as success only for itself, in all four cases: push pending, push red with the PR open, PR opened after a red push (the skip being the newer entry), and PR reopened on a red head.
3. **The condition and the push filter stay equal.** `test_ci_workflow.py` compares their branch names, and fails when either changes alone. It also fails when `push` holds any key but `branches`, such as `paths`, `paths-ignore`, or `branches-ignore`: each would leave a commit the condition skips without a push run. And it pins the condition's form: the live evidence covers that form only, so a new form needs a new live test.
4. **The filter crosses `/`.** The push filter names `feat/sprint-**`. GitHub's filter pattern cheat sheet states that `**` matches `/` in branch names and `*` does not, so a head such as `feat/sprint-1-a/b` gets its push run. This closes the `/` gap at its source, where the gate actually runs.
5. **The helpers do not read a skip as a gate.** When `Universal Quality Gate` has entries on a head and each is skipped or neutral, no gate ran. `scripts/agent_merge.py` refuses at `checks`, naming the cause. `scripts/pr_wait.py` reports it as pending, because a push run may simply not have started, and names it; every other skipped or neutral check still counts as passed. This layer depends on no GitHub matching rule, so it covers every head name, and any other reason a push run is missing. A real gate entry beside a skip is judged as before, and a head with no gate entry at all is not touched, since a project may have no such job. `scripts/tip_status.py` already required a push run.
6. **PR Hygiene refuses a case variant.** `scripts/pr_checks.py` fails a head that differs only in case from a push-covered name (`Dev`, `MAIN`, `Feat/Sprint-1-x`), also in `--local`, before the push. GitHub's documentation does not state whether a branch filter ignores case, so this layer does not depend on the answer: the name is refused, and the author hears why. It does not tell forks apart, so a fork's head named so fails too, though its gate runs.

## Alternatives Considered

| Alternative | Reason Not Chosen |
|---|---|
| Narrow `push` to `main` and `dev` | Removes the sprint-tip run that gate `tip` and `tip_status.py` need. |
| A concurrency group keyed on the commit | Two runs can still start, and a cancelled run is a failed required check. |
| A third-party dedup action (`skip-duplicate-actions`) | Works, but adds a dependency to the gate of every project. |
| Narrow the condition to match the filter exactly | A new form of the condition needs a new live test, and the comparisons GitHub documents for expressions ignore case. |

## Consequences

**Positive**:
- One Quality Gate runs per commit on sprint, release, back-merge, and catch-up PRs, which halves their runner use and queue time.

**Negative / Trade-offs**:
- **Lost merge-result test.** A `pull_request` run tests the merge of head and base; a push run tests the head alone. Such a PR is no longer tested against a base it does not contain, whether the base moved before or after its last push. The result is tested only by the push run on the base after the merge, and the sprint-into-`proto/<name>` route has no such run, because `proto/*` is not in the push filter; the merge helper's rule that a head contains its latest base covers that route.
- **PR Hygiene alone checks such a PR.** The gate ran `scripts/pr_checks.py` only on a `pull_request` event, so on these PRs the check moves out of the required `Universal Quality Gate`. `pr-checks.yml` still runs it on every PR, but it is not a required check: a red PR Hygiene stops the merge helper, not a maintainer's merge.
- **Skipped entries beside the push run's.** Such a PR holds the push run's gate entry and one skipped entry per `pull_request` run: on the scratch PR #559 the rollup held one failure and three skipped. The CI step summary of such a PR is on the push run.
- **Limit on `dev` and `main`.** Their merge state is always `BLOCKED`, for everyone and even on green: the `update` rule has one way through, the admin pull request bypass. So merge state says nothing there, and a red required check does not stop the maintainer's bypass merge mechanically. That was already so before this decision.
- **What the live test did not cover.** It ran into a scratch sprint branch, whose ruleset requires the same check from the same app, not into `dev` or `main`, and nobody viewed the merge box, so how it shows these entries is unknown. Only rulesets were tested: classic branch protection, which a project may use for the required check, was not. Neither was a skipped entry with no push entry beside it, which rests on GitHub's documentation, nor the `**` filter on a real branch, which rests on the cheat sheet. Fork PRs were covered by reading the condition, not by a live run.
- **What stays open.** The helpers and the PR Hygiene row stop agents, not a person. PR Hygiene is not a required check, so a person merging a case-variant head sees only a red non-required check; if a branch filter does not match that head, its required check still reads as passed on skipped entries. The same holds for two other heads a person could merge with no gate behind them, by reading the documentation, not by a run: a head commit pushed with `GITHUB_TOKEN`, which starts no push run (no template workflow pushes such a commit today), and a head whose own `ci.yml` has no or a narrower filter, because a push reads the head's file and a `pull_request` the merge ref. `test_ci_workflow.py` cannot catch that last head, because it runs inside the gate that head does not run. The helpers refuse all of these.

## Validation

The test result on #542 is the evidence for the design. `test_ci_workflow.py` pins the condition, its equality with the push filter, that `branches` is the filter's only key, that every head the condition skips has a push run under the documented wildcards, and that no job runs outside `settings`; `test_pr_wait.py`, `test_agent_merge.py`, and `test_tip_status.py` pin that a skipped `pull_request` entry beside a push entry takes that entry's result, and the first two that a gate with only skipped entries does not pass; `test_pr_checks.py` pins the case row. The first sprint and release PRs after the merge should each show one run per commit.
