---
description: Run the repository validation gates and report mechanical evidence
---

# /validate

Run the gates from `AGENTS.md` Section 7 and report their results. Do not fix anything unless the user asks. This command produces evidence only.

1. Read `.agents/config.json`. For each of `lint_command`, `test_command`, `coverage_command`, and `integration_test_command`: skip it if it is empty or still a `{{PLACEHOLDER}}`, and say so.
2. Run, in order, and capture exit codes:
   1. `git status --short` and `git diff --stat`
   2. `python3 -m json.tool .agents/config.json > /dev/null`
   3. `scripts/sync-claude-skills.sh --check`
   4. `python3 -m unittest discover -s .agents/policy/tests`
   5. the configured lint, test, coverage, and integration commands To keep long output out of this context, delegate step 2.5 to the `verifier` subagent.
3. Report a table: gate | command | exit code | one-line result. Then list the untracked or unintended files from step 2.1.
4. End with `PASS` only if every gate that ran exited 0. Otherwise end with `FAIL` and name the first failing gate.
