---
name: repository-validation
description: >-
  Final validation before declaring work complete. Use before telling the user a task is
  done, before opening a pull request, and after any change to .agents/config.json. Runs the
  git hygiene, diff review, config, and test gates.
---

## Validation Procedure

Execute all applicable checks below in order. Never bypass any step. The working tree state rule (`AGENTS.md` Section 3) decides when a clean pushed head may cite CI for a gate in steps 3 and 4.

---

### 1. Git Tracking & Diff Validation

```bash
git status --short
```
- Must produce empty output. No untracked, modified, or staged ephemeral files.
- If ephemeral files exist, delete them before proceeding.
- Never commit: `.agents/memory/`, `docs/tasks/`, `docs/drafts/`, `docs/research/`.

```bash
git diff
```
- Review every line changed. Confirm only the intended modifications are present.
- If unintended changes are present, reset them with `git checkout -- <file>`.

---

### 2. Configuration Validation

If `.agents/config.json` was modified:
```bash
python3 -m json.tool .agents/config.json > /dev/null
```
- Must succeed (exit 0). Fix any JSON syntax errors before proceeding.

---

### 3. Test & Coverage Quality Gate

Run the test suite:
```bash
# Command configured in .agents/config.json → "test_command"
{{TEST_COMMAND}}
```
- Must exit 0 (all tests pass). Fix any failing tests before committing.

Run coverage (if coverage_command is configured):
```bash
# Command configured in .agents/config.json → "coverage_command"
{{COVERAGE_COMMAND}}
```
- Total coverage must meet or exceed `{{COVERAGE_THRESHOLD}}%`.
- If coverage drops below threshold, add tests. Never lower the threshold.

---

### 4. Static Analysis

```bash
# Command configured in .agents/config.json → "lint_command"
{{LINT_COMMAND}}
```
- Must exit 0. Fix all linting errors before committing.

---

### 5. Infrastructure Configuration Validation (Docker Projects Only)

If changes were made to `docker-compose.yml` or container definitions:
```bash
docker compose config
```
- Must succeed (exit 0). Fix any structural errors before proceeding.

---

### 6. Pull Request Audit Procedure

When drafting or submitting a PR:
1. Retrieve the full commit history:
   ```bash
   git log --reverse --format="%h %s" <base>..<branch>
   ```
2. Inspect individual commits:
   ```bash
   git show <commit> --stat
   ```
3. Ensure the PR title and description accurately represent the distilled value of the commits — derived from actual commit log, never inferred from branch names or guesses.

---

### 7. Failure Handling

If any validator fails, treat it as a **blocking failure**:
- Fix the underlying issue.
- Re-run the validator to confirm resolution.
- Never mark a task complete with outstanding failures.
- Never use `|| true` or `2>/dev/null` to suppress failures.
