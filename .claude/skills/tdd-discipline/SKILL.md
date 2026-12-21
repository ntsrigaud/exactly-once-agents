---
name: tdd-discipline
description: >-
  Enforce the TDD red-green-refactor cycle during feature implementation or bug fixing.
  Activate for every new feature, bug fix, or behavior change to prevent test-after-the-fact
  drift — the most common agent failure mode in code generation.
---

## Why TDD Matters for Agents

AI agents tend to skip the **Red phase** — writing tests after code is already implemented. This produces code that "passes" but may not correctly implement the requirements. TDD enforced as a mandatory discipline prevents this failure mode and catches specification drift early.

---

## 1. The Three Laws of TDD (Agent Variant)

### Law 1 — RED: Write a Failing Test First
- Write a test that precisely specifies the new behavior.
- Run the test suite: confirm the new test FAILS.
- **Never write production code until a failing test exists.**
- If you cannot write a failing test, the specification is too vague. Stop and clarify.

```bash
# Confirm the test fails before proceeding
{{TEST_COMMAND}}
# Expected: test suite reports failure on the new test
```

### Law 2 — GREEN: Write the Minimum Code to Pass
- Write only the code required to make the failing test pass.
- No speculative generalization ("I'll add this feature while I'm here").
- Run the test suite: confirm ALL tests pass.

```bash
{{TEST_COMMAND}}
# Expected: all tests pass including the new one
```

### Law 3 — REFACTOR: Clean Without Changing Behavior
- Improve structure, naming, and clarity.
- Do not change observable behavior.
- Run the test suite after every refactor step: confirm tests still pass.

```bash
{{TEST_COMMAND}}
# Expected: all tests still pass after refactoring
```

---

## 2. Verification Gate

**Never proceed to the next RED phase until the current cycle is mechanically verified:**
- GREEN phase: `{{TEST_COMMAND}}` exits 0.
- REFACTOR phase: `{{TEST_COMMAND}}` exits 0 AND `{{COVERAGE_COMMAND}}` meets threshold.

Reporting "tests pass" without running the command is strictly forbidden. These runs are local: every cycle is authoring under the working tree state rule (`AGENTS.md` Section 3).

---

## 3. Behaviour Check

A test proves behaviour only when it reacts to behaviour. Before you call a test done, picture two edits to the code it covers:
- **A refactor that keeps behaviour** (rename an internal helper, reorder private steps, inline a function): the test must stay green. If it would fail, it is coupled to the implementation: test through the public interface instead.
- **A change that breaks behaviour** (return a wrong value, drop a branch the acceptance criterion needs): the test must turn red. If it would still pass, it asserts too little: tighten it.

**Never weaken an assertion to make a change pass.** Loosening an expected value, widening a tolerance, deleting a check, or skipping a test that a change broke hides the regression the test exists to catch. When the assertion itself is wrong because the specification changed, update it and name that change (the ticket or criterion) in the commit body.

---

## 4. BDD Acceptance Criteria Integration

For user-facing features, write the test using Gherkin-style Given/When/Then scenarios derived from the ticket's acceptance criteria:

```
Given <precondition>
When <action>
Then <expected outcome>
```

Each acceptance criterion maps to exactly one test case. If the ticket has no acceptance criteria, stop and add them before writing any code.

---

## 5. Test Naming Convention

Tests must be named to describe the behavior being verified, not the implementation:

| Good | Bad |
|---|---|
| `test_parse_fails_on_empty_input` | `test_parse_function` |
| `test_user_cannot_login_with_wrong_password` | `test_login` |
| `test_matrix_multiply_returns_correct_shape` | `test_multiply` |

---

## 6. TDD in Multi-Phase Tasks

When a task spans multiple phases (see `agent-task-state`):
- Each phase ends with a complete RED-GREEN-REFACTOR cycle.
- Never carry an unverified (non-Green) state across a phase boundary.
- Record the passing test suite state in the task file `docs/tasks/<slug>.md`.

---

## 7. Applies To All Languages

| Language | Test Framework Examples |
|---|---|
| Python | `pytest`, `unittest` |
| C++ | `GoogleTest`, `Catch2`, `doctest` |
| TypeScript/JS | `Jest`, `Vitest`, `Mocha` |
| Rust | Built-in `cargo test` |

Use whichever is configured in `.agents/config.json → "test_command"`.
