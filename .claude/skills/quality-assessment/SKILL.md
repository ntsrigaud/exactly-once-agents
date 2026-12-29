---
name: quality-assessment
description: >-
  Run quality assessment gates — linting, testing, coverage, and code review — before
  committing or submitting a pull request. Activate before any commit that modifies
  production code, and always before submitting a PR.
---

## Quality Gate Pipeline

Execute gates in this order. **Stop and fix before proceeding if any gate fails.**

---

### Gate 1 — Static Analysis (Linting)

```bash
{{LINT_COMMAND}}
```
- Must exit 0 with no errors.
- Warnings are acceptable unless the project treats warnings as errors.
- Fix all errors before proceeding to Gate 2.

---

### Gate 2 — Unit & Integration Tests

```bash
{{TEST_COMMAND}}
```
- Must exit 0 (all tests pass).
- No test marked as skipped without a documented reason.
- New code paths must have test coverage (see Gate 3).

---

### Gate 3 — Coverage Threshold

```bash
{{COVERAGE_COMMAND}}
```
- Total coverage must meet or exceed `{{COVERAGE_THRESHOLD}}%` (configured in `.agents/config.json → "coverage_threshold"`).
- The command itself must **fail** below the threshold (template ADR 0005). A command that only prints coverage is not a gate: it exits 0 at any coverage, and CI's Gate 4 warns about it. Pass the threshold to the tool (`--cov-fail-under`, `--fail-under-line`, `--coverageThreshold`), or have a `make coverage` target read it from config:
  ```make
  COVERAGE_THRESHOLD := $(shell python3 -c "import json; print(json.load(open('.agents/config.json'))['coverage_threshold'])")
  ```
- New files must not reduce overall coverage.
- If coverage drops, add tests before proceeding.

---

### Gate 4 — Integration Tests (if configured)

```bash
{{INTEGRATION_TEST_COMMAND}}
```
- Run only if `integration_test_command` is non-empty in `.agents/config.json`.
- Must exit 0.

---

### Gate 5 — Git Hygiene

```bash
git status --short
```
- Output must be empty (no untracked, modified, or staged files outside the intended change).
- If ephemeral files exist (temp scripts, debug files), delete them before committing.

```bash
git diff --stat
```
- Review every changed file. Confirm no unintended modifications.
- Never commit files from: `.agents/memory/`, `docs/tasks/`, `docs/drafts/`, `docs/research/`.

---

### Gate 6 — Commit & PR Pre-flight

Before committing:
- [ ] All gates 1–5 pass.
- [ ] Commit message follows Conventional Commits format (see `git-orchestration`).
- [ ] Each file is staged individually (`git add <file>` — never `git add .`).

Before submitting a PR:
- [ ] All gates 1–5 pass on the feature branch.
- [ ] PR title matches Conventional Commits format (aim for 70 chars or fewer; CI fails over 75; no emojis).
- [ ] PR description is derived from `git log --reverse <base>..<branch>`, not inferred.
- [ ] PR is linked to a GitHub issue (via "Closes #<id>" in the body).

---

### Eval Runs (not a gate)

An eval run is required before merging a change to a role definition or to a section a role loads; who runs it, how, and where its results go: template ADR 0078.

---

## Auto-Blocking Rules

**Never**:
- Mark a task complete if any gate fails.
- Use `|| true` or `2>/dev/null` to suppress gate failures.
- Skip a gate due to time pressure or confidence.
- Commit ephemeral agent artifacts (scratch scripts, temp files, checkpoint state).

---

## Project Type Overrides

Adjust commands based on project type (configured during `/setup`):

| Project Type | Typical Commands |
|---|---|
| Python | `ruff check .` / `pytest` / `pytest --cov --cov-fail-under=<threshold>` |
| C++ | `clang-tidy` / `ctest` / `gcovr --fail-under-line <threshold>` |
| TypeScript | `eslint .` / `jest` / `jest --coverage --coverageThreshold='{"global":{"lines":<threshold>}}'` |
| Generic Makefile | `make lint` / `make test` / `make coverage` |

All commands are stored in `.agents/config.json` — not hard-coded here.

---

## Remote CI/CD Observability & Failure Triage

After submitting a Pull Request, agents must monitor remote CI execution to ensure continuous observability:

### 1. Remote Status Check
Query the status of CI runs for the active branch:
```bash
gh run list --branch <feature-branch> --limit 1
```
Check PR check statuses:
```bash
gh pr checks
```

### 2. Log Triage & Root-Cause Extraction
If a remote CI job fails, inspect only the failed step logs:
```bash
gh run view <run-id> --log-failed
```

### 3. Mandatory Local Reproduction
**Strict Invariant**: Agents are strictly forbidden from committing speculative fixes directly to remote to "test in CI".
1. Reproduce the exact failing command locally using the parameters reported in CI logs.
2. Implement the minimal fix.
3. Verify that the local command exits 0.
4. Commit atomically and push.

### 4. Two-Strike Circuit Breaker on CI Failures
If remote CI fails twice sequentially on the same PR:
1. Immediately declare the automated CI triage loop aborted.
2. Do NOT attempt a third commit iteration.
3. Output the exact failure snippet from `gh run view <run-id> --log-failed`.
4. Request human intervention to resolve environmental, runner, or secret dependencies.

