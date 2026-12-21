# 0009: Project-Owned Extensions

**Date**: 2026-09-30
**Status**: Accepted
**Amended by**: [0012](./0012-light-job-runner-variables.md), [0044](./0044-ci-runners-from-repository-variables.md)

## Context

`scripts/install.sh --update` overwrites every template-owned file. Projects that needed more than the template offered edited those files, and lost the edits on the next update:
- **Neo** re-added its Rust CI steps (build cache, `cargo-llvm-cov`, `cargo-deny`) after every update until they were upstreamed (template #35).
- **Astro** re-applied patches to `policy.py` and its tests, `AGENTS.md`, `.claude/settings.json`, and `ci.yml`:
  - a narrow exception that lets agents restart its own services (its ADR 0008);
  - stricter prune rules;
  - a self-hosted GPU runner, a 60-minute timeout, Node, a GHCR login, a build of the image under test, a release gate, and a cleanup step.

Two CI costs came with the shared `ci.yml`:
- **Stack-specific steps cost every project.** Upstreaming Neo's Rust steps put them in every project's gate. GitHub downloads every action a job names before any step runs, even when the step is skipped, so non-Rust projects paid for them.
- **Edits restarted the full gate.** v3.0.1 added `edited` to its triggers so that title edits are re-checked, and with `cancel-in-progress` an edit cancelled the running gate. On Astro, that meant a 9-minute GPU rebuild per edit.

## Decision

1. **CI extension points**, all optional and project-owned; the installer never overwrites them:
   - `.agents/config.json → ci_runs_on` (a label or a list of labels; default `ubuntu-latest`) and `ci_timeout_minutes` (default 60). A small `CI Settings` job reads them, and the Universal Quality Gate runs on the result.
   - `.github/actions/project-setup/action.yml` runs after checkout, for stack tools, images, and project checks. `.github/actions/project-teardown/action.yml` runs last, even after a failure, for cleanup.
   - Python is set up only on GitHub-hosted runners; self-hosted runners bring their own.
   - Stack-specific steps leave the template's `ci.yml`. For a project with a `Cargo.toml` and no setup action, the installer creates one with the Rust steps (`components/project-setup/rust/`), once.
2. **PR hygiene in one script**:
   - `scripts/pr_checks.py` checks the title format, scopes that repeat the type, and AI attribution in the commits and body.
   - The Universal Quality Gate runs it on PRs.
   - A tiny `PR Hygiene` workflow (`pr-checks.yml`, GitHub-hosted) runs it on every PR event including `edited`. The full gate no longer runs on edits.
3. **Policy extension**: `.agents/policy/project_policy.py` is project-owned and optional.
   - `RULES` adds deny or ask rules; a rule that allows is rejected.
   - `exempt(rule_id, segment, config)` exempts one command from one of the `EXEMPTABLE` infrastructure rules (`compose-lifecycle`, `container-termination`, `make-infrastructure`), checked per command segment.
   - The human-in-the-loop gates, staging, local merges, and pruning are never exemptable.
   - A broken file raises, and the adapters fail closed.
   - Its tests live in `.agents/policy/tests/test_project_policy.py`.
   - Both files sit under `.agents/`, a default protected path, so agents cannot merge changes to them.
4. **Settings exemptions**: `.agents/config.json → permission_exemptions` lists template permission rules the project removed on purpose; updates do not add them back to `.claude/settings.json`.

## Alternatives Considered

| Alternative | Reason Not Chosen |
|---|---|
| Keep local patches and re-apply them after each update | Error-prone and silent: an update that forgets a patch loosens or breaks the project. |
| Upstream every project's steps into `ci.yml` behind `if:` conditions | Every project downloads every stack's actions, and the file grows with each adopter. |
| A repository variable for the runner labels | Only repository admins can set variables; config keeps settings declarative and reviewable. |
| Let projects exempt any template rule | The exemption point would also bypass merge and release gates; only operations on the project's own services are exemptable. |
| Keep `edited` on the full gate | Every edit restarts the most expensive job and cancels the running one. |

## Consequences

**Positive**:
- Project customizations survive updates.
- `ci.yml` and the policy stay identical to the template in every project.
- Edits re-run only a small hosted job.

**Negative / Trade-offs**:
- The `CI Settings` job adds a few seconds of hosted runner time to every run.
- The hygiene checks are a separate `PR Hygiene` check. Rulesets still require only the Universal Quality Gate, which runs the same script on every push; the merge helper requires every check to pass.
- A project's `exempt` function is code the template cannot review; its own tests and ADR carry that burden.

## Validation

- Tests:
  - `test_pr_checks.py` covers each hygiene check;
  - `test_ci_workflow.py` checks the triggers, the settings job, both hooks, and that no stack-specific action remains;
  - `test_policy.py` checks project rules, the narrow exemption, the non-exemptable gates, and loading from the file;
  - `test_adapters.py` shows that a broken extension fails closed in both adapters;
  - `test_install.py` covers the defaults, surviving files, permission exemptions, and the Rust action created once.
- On adoption, Astro's `ci.yml`, `policy.py`, and tests become identical to the template's.

## References

- Template ADR 0004 (runtime adapters), 0005 (delivery controls), 0008 (delivery modes).
- `docs/tasks` plan "template v3.2.0 (project-owned extensions survive updates)".
