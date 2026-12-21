# 0012: Repository Variables Choose the Light Jobs' Runners

**Date**: 2026-10-09
**Status**: Accepted (amends 0009: the runner of the `CI Settings` and `PR Hygiene` jobs)
**Amended by**: [0044](./0044-ci-runners-from-repository-variables.md)

## Context

Template ADR 0009 lets a project move the Universal Quality Gate to its own runners with `.agents/config.json → ci_runs_on`. Three small jobs stayed hard-coded to `ubuntu-latest`:

- `CI Settings` in `ci.yml`, which reads `ci_runs_on` and `ci_timeout_minutes` for the gate;
- `PR Hygiene` in `pr-checks.yml`, which runs `scripts/pr_checks.py` on every PR event;
- `sync` in the optional `project-sync.yml` (template ADRs 0006 and 0010).

A project that runs all of its CI on self-hosted runners (to keep CI off GitHub-hosted minutes, or because hosted runners are not available to it) cannot move them. `ci_runs_on` cannot help: `CI Settings` needs a runner before it can check out and read `.agents/config.json`, and a job's `runs-on` cannot read the outputs of its own steps. At job level, the only project setting a workflow can read is a repository variable (`vars`).

## Decision

1. **Two optional repository variables**, each a JSON runner spec: a quoted label (`"self-hosted"`) or a JSON array of labels (`["self-hosted", "linux"]`).
   - `CI_LIGHT_RUNS_ON` chooses the runner of `CI Settings` (`ci.yml`) and `PR Hygiene` (`pr-checks.yml`).
   - `PROJECT_SYNC_RUNS_ON` chooses the runner of the `sync` job (`project-sync.yml`).
2. **Hosted by default.** Each job reads `runs-on: ${{ fromJSON(vars.<VARIABLE> || '"ubuntu-latest"') }}`: with the variable unset, every project runs exactly as before.
3. **The gate is unchanged.** The Universal Quality Gate still runs on `ci_runs_on` through `needs.settings` (template ADR 0009); the variables choose only the light jobs.
4. **Break-glass.** When the self-hosted runners are down, a maintainer deletes `CI_LIGHT_RUNS_ON` in the repository settings. `CI Settings` and `PR Hygiene` return to hosted runners with no PR, so the one-line PR that sets `ci_runs_on` back to `ubuntu-latest` can pass CI and merge.
5. **Tests.** `test_ci_workflow.py` checks the exact expressions and their `"ubuntu-latest"` default, that the gate still uses `fromJSON(needs.settings.outputs.runs-on)`, and that no job-level `runs-on` or `timeout-minutes` reads `steps.`.

## Security Notes

- **`PROJECT_SYNC_RUNS_ON`** must name a runner that never executes PR code and keeps no state between jobs. The `sync` job receives `PROJECT_TOKEN`, a personal access token with project access; a runner shared with PR jobs, or one that keeps files between jobs, could leak it.
- **`CI_LIGHT_RUNS_ON`** names a runner that runs PR code: `PR Hygiene` checks out the PR head and runs its `scripts/pr_checks.py`. That runner must keep no state between jobs (an ephemeral runner, no persistent cache volumes) and hold no secrets (no credentials in its environment, home directory, or mounted volumes).
- Self-hosted runners must have `python3` on their `PATH`: neither light job sets up Python.
- Only collaborators with admin access to the repository can set or delete variables; agent identities must not have it, so an agent cannot move these jobs.

## Alternatives Considered

| Alternative | Reason Not Chosen |
|---|---|
| Read the runner of `CI Settings` from `ci_runs_on` | The job needs a runner before it can read the config, and `runs-on` cannot read step outputs. |
| One variable for all three jobs | `sync` holds `PROJECT_TOKEN` and must not share a runner with jobs that run PR code. |
| Move the gate's runner to a variable too (drop `ci_runs_on`) | Config keeps the gate's runner declarative and reviewed in PRs (template ADR 0009); only the light jobs need a variable. |
| A plain label instead of a JSON spec | A plain label cannot express a list of labels; `fromJSON` takes both. |
| Keep the light jobs on hosted runners | Projects without hosted minutes, or that keep CI off GitHub-hosted runners, could not run CI at all. |

## Consequences

**Positive**:
- A project can run every template job on its own runners.
- Projects that set nothing are unchanged.
- The break-glass needs no PR and no workflow edit.

**Negative / Trade-offs**:
- The runner of two jobs is a repository setting, not a reviewed config change; it does not show in the repository history.
- A wrong value (not valid JSON, or a label no runner has) fails or queues the jobs; the fix is to correct or delete the variable.
- A self-hosted runner for `PR Hygiene` runs code from every PR, including fork PRs where the repository allows them to run workflows.

## References

- Template ADR 0006 and 0010 (project board sync), 0009 (project-owned extensions).
- GitHub docs: "Store information in variables" and "Choosing the runner for a job".
