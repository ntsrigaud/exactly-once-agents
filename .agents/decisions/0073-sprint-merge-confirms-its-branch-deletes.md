# 0073: Under `remote_cleanup: ci` the Sprint PR Merge Confirms Its Branch Deletes

**Date**: 2026-12-19
**Status**: Accepted — Amends [0046](./0046-remote-ref-delete-gate.md), [0072](./0072-janitor-batch-delete-is-the-main-sessions.md)

## Context

Template ADR 0046 made every push that deletes a remote ref a human-in-the-loop gate, and template ADR 0072 gave the batch delete of a sprint's merged ticket heads, `python3 scripts/agents_clean.py --remote --delete --sprint <issue>`, to the main session alone, its prompt being the maintainer's confirmation. When the maintainer merges the sprint PR and steps away, the Lead stops at that prompt; when the delete is put off, merged heads pile up across sprints (#1317). Sprint branches were not deleted at all: the janitor keeps them while origin has them, and `delete_branch_on_merge` stays off.

Template ADR 0052 already settled the same shape for releases: the maintainer's merge of the release PR is the approval, and a workflow that runs only default-branch code does the writes with `GITHUB_TOKEN`. Issue #1494 applies it to a sprint's branches: `.github/workflows/sprint-cleanup.yml` runs `scripts/agents_clean.py --ci` on the merge of a sprint PR (PRs #1559 and #1560).

Maintainer decisions: the M30 plan (Sprint 88, planned 2026-12-17) approved #1494 with this ADR as its criterion AC9, amending template ADRs 0046 and 0072; and on 2026-12-19, at the review of PR #1560, the maintainer decided that the cleanup job reuses the `RELEASE_RUNS_ON` runner variable.

## Decision

1. **The sprint PR merge confirms the sprint's deletes.** Under `.agents/config.json → remote_cleanup: ci`, the maintainer's merge of a sprint PR (a `feat/sprint-<N>-*` head of the same repository) into `dev` or a `proto/*` branch confirms the delete of every branch that sprint merged: each ticket head, each lettered head of a split ticket, the changelog head, and the sprint branch at the sprint PR's head SHA. The workflow deletes them, one leased push each, on that event. A head is deleted when its ticket closes or is integrated, never at its ticket PR's merge, so an agent-merged ticket PR deletes nothing.
2. **The sweep is confirmed by its start.** A `workflow_dispatch` run lists every merged head and sprint branch of a closed sprint still on origin; it deletes them only when the maintainer starts it with `delete: true`, and that start is the confirmation. The weekly scheduled run only lists.
3. **Each delete is proved and recorded.** A ref is deleted only when its PR merged, origin's tip still equals that PR's head (the lease), its name matches a ticket, changelog or sprint pattern of `scripts/lib/branches.py`, and no open PR uses it as head or base; `dev`, `main`, `proto/*`, release, hotfix and back-merge branches never are. The job summary and one comment on the sprint issue list each deleted ref with its SHA and restore command, and each kept ref with its reason; a failed delete fails the job and names its leased hand command.
4. **The runner.** The cleanup job runs on the repository variable `RELEASE_RUNS_ON`, else `ubuntu-latest` (template ADR 0044): the runner of the other job that holds a write token and checks out only the default branch, the same trust profile, so no new variable is added.
5. **The hand command stays a fallback.** Template ADR 0072 stands for `agents_clean.py --remote --delete`: the policy asks the main session and denies every subagent, and under `ci` it and the sweep are named only as fallbacks for a ref the workflow kept. Template ADR 0046 stands for every other remote delete. `per_pr` and `sprint_batch` keep the flow of template ADR 0072.

## Alternatives Considered

| Alternative | Reason Not Chosen |
|---|---|
| GitHub's automatic deletion of head branches | No pattern filter or lease; it deletes every merged head, `dev` as a release PR's head included, and asks nothing for agent-merged ticket PRs. |
| Delete each head at its ticket PR's merge | An agent merges ticket PRs in `delegated` mode, so the delete would have no maintainer confirmation (template ADRs 0046, 0072). |
| Keep the main session's prompt as the only path | The Lead blocks whenever the maintainer is away, and put-off deletes pile up (#1317). |
| A new runner variable for the cleanup job | The job's trust profile equals the release job's: a write token and default-branch code only (maintainer decision, 2026-12-19). |

## Consequences

**Positive**:
- The Lead never waits on a delete prompt after a sprint merge, and no merged branch of a sprint is left behind.
- Every delete is leased, restorable from the record on the sprint issue, and a rerun deletes nothing.

**Negative / Trade-offs**:
- `pull_request_target` runs the default branch's workflow and script, so the cleanup acts only once the release that ships it reaches `main`.
- A PR closed into a base other than `dev` or `proto/*` starts no run, and an unmerged or non-sprint close shows only a skipped job, so those events log nothing of their own.
- The weekly listing runs in every project that installs the workflow, on its `RELEASE_RUNS_ON` runner, also where `remote_cleanup` is not `ci`, only to log the skip.

## Validation

`.agents/policy/tests/test_agents_clean.py` (`SprintCleanupTest`, `CiCleanupEventTest`, `CiSweepTest`, `CiRecordTest`, `CiFailureTest`, `CiSprintMergeTest`, `CiEntryTest`) and `.agents/policy/tests/test_ci_workflow.py` (`SprintCleanupWorkflowTest`), from PRs #1559 and #1560; the `ci` lines of `scripts/agent_merge.py`, `scripts/agents_clean.py` and `scripts/sprint_preflight.py` in `test_agent_merge.py`, `test_agents_clean.py` and `test_sprint_preflight.py`.

## References

- [template ADR 0044](./0044-ci-runners-from-repository-variables.md), [template ADR 0046](./0046-remote-ref-delete-gate.md), [template ADR 0052](./0052-ci-publishes-the-release-on-the-merge.md), [template ADR 0072](./0072-janitor-batch-delete-is-the-main-sessions.md).
- Issues #1494, #1317; PRs #1559, #1560.
