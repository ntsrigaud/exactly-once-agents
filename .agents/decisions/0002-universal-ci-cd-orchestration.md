# 0002: Universal CI/CD Orchestration Architecture

**Date**: 2026-09-20
**Status**: Accepted

## Context

AI coding agents working across heterogeneous software repositories require objective, continuous observability and automated regression prevention. Relying solely on local agent discipline (pre-commit quality gates) creates severe risks:

1. Local gates may be bypassed or inconsistently executed across diverse agent runtimes.
2. Ephemeral artifacts (agent session memory, task execution plans, uncommitted drafts) risk being accidentally staged and merged into mainline branches.
3. Upstream changes to the universal template itself (configuration schemas, installer scripts, skill frontmatter) require automated verification before being published or distributed.
4. Downstream projects adopting the template need an out-of-the-box CI pipeline that respects their specific tech stack without requiring manual per-project workflow authoring.

## Decision

We adopt a **Two-Tier Universal CI/CD Orchestration Architecture**:

### 1. Two-Tier Pipeline Model

- **Tier 1 (Upstream Template CI — `.github/workflows/template-ci.yml`)**: Dedicated verification pipeline for the `skills` template repository. Automatically validates:
  - `.agents/config.json` schema and JSON syntax.
  - YAML frontmatter completeness across all skill definition files (`.agents/skills/*/SKILL.md`).
  - End-to-end installer operations (`scripts/install.sh --version`, fresh installation, and non-destructive `--update`).
  - Zero project-specific token leaks in template assets.
  - Git hygiene and exclusion of ephemeral artifacts.
- **Tier 2 (Downstream Project Quality Gate — `.github/workflows/ci.yml`)**: Declarative, stack-agnostic quality gate scaffolded into target projects via `scripts/install.sh`. Automatically validates:
  - JSON validity of `.agents/config.json`.
  - Ephemeral leak prevention (`.agents/memory/`, `docs/tasks/`, `docs/drafts/`, `docs/research/`).
  - Conventional Commit PR title formatting.
  - Dynamic execution of `lint_command`, `test_command`, and `coverage_command` read directly from `.agents/config.json`.

### 2. Declarative Config-Driven Execution

CI jobs avoid hardcoding language-specific tools (e.g. `pytest`, `npm test`, `ctest`). The downstream workflow dynamically extracts execution commands from `.agents/config.json`. If a project defines a Makefile interface, CI invokes the standard targets (`make lint`, `make test`, `make coverage`).

### 3. Progressive Disclosure & Observability

CI jobs emit concise, human- and machine-readable GitHub Step Summaries (`$GITHUB_STEP_SUMMARY`) displaying pass/fail indicators, test run status, and coverage thresholds.

### 4. Agent Remote CI Observability Protocol

AI agents are equipped with standard inspection procedures via the GitHub CLI:

- Query status: `gh run list --branch <branch> --limit 1`
- Triage logs: `gh run view <run-id> --log-failed`
- **Mandatory Local Reproduction**: Agents are strictly forbidden from pushing speculative commits to remote to "test CI". Failures must be reproduced and resolved locally first.
- **Two-Strike Circuit Breaker**: If remote CI fails twice on the same PR iteration, the agent must halt autonomous retries, output diagnostic error logs, and request human-in-the-loop review.

## Alternatives Considered

| Alternative                                        | Reason Not Chosen                                                                               |
| -------------------------------------------------- | ----------------------------------------------------------------------------------------------- |
| Hardcoded language workflows (e.g. Python-only CI) | Breaks portability; non-Python repositories would fail or require complete workflow replacement |
| Local git pre-commit hooks only                    | Easily bypassed; provides zero observability for team members or PR reviewers                   |
| Third-party SaaS CI bots                           | Introduces vendor lock-in, recurring costs, and security exposure for private repositories      |
| Monolithic Docker container for all CI runs        | High build/pull latency; excessive overhead for lightweight repositories                        |

## Consequences

**Positive**:

- Every PR receives objective, automated validation matching the 6-stage quality assessment pipeline.
- Accidental commits of ephemeral agent memory or research drafts are blocked before merging.
- Template distribution includes turnkey CI/CD without manual setup overhead.
- AI agents follow disciplined remote failure triage with circuit-breaker protection.

**Negative / Trade-offs**:

- Downstream projects using specialized native libraries or GPU hardware must configure appropriate GitHub Actions runners or container environments.
- Projects without tests must configure non-failing baseline commands (e.g. `true` or `echo "No tests configured"`) until test suites are authored.

## Validation

This design is validated when:

- Template CI passes on `skills` repository PRs and pushes to `main`.
- `scripts/install.sh` successfully scaffolds `.github/workflows/ci.yml` in fresh and update runs.
- Downstream CI dynamically parses `.agents/config.json` and runs declared commands without modification.
- Attempting to commit files in `.agents/memory/` triggers a deterministic CI failure.
