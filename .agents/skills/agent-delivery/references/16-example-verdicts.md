## 16. Example Verdicts

Four annotated verdicts in the format of Section 3, step 2, on one made-up ticket, #4242, "exit 2 on an empty input file": **AC1** is tested (`tests/test_parse.py:ParseTest.test_empty_input_exits_2`), **AC2** is `(doc)` (a README line). Read them before writing a verdict. Each **Reads as** line states what `parse` and `table_answers` of `scripts/lib/verdicts.py` read in the example, and `.agents/policy/tests/test_example_verdicts.py` holds each example to it.

### An Approval

Every criterion has the Reviewer's own evidence, the tested one with its red-on-base line, and every claim of the PR body is checked.

```text
Findings: none.

| Criterion | Result | Evidence |
|---|---|---|
| AC1 | MET | the test passes on the head; base run: `tests on base: FAILED, exit 1 (tests/test_parse.py:ParseTest.test_empty_input_exits_2)` |
| AC2 | MET | README.md:42 on the head: "An empty input file exits 2." |
| STORY | MET | `python3 scripts/parse.py empty.txt` exits 2 on the head and names the file |

| Claim | Result | Evidence |
|---|---|---|
| Changelog: an empty input file exits 2 | MET | the AC1 test and the run above |
| Verification AC1 | MET | red commit 1a2b3c4 is the PR's first commit; the base run above |
| Verification AC2 | MET | the quoted line is README.md:42 |

REVIEW-VERDICT: APPROVE
REVIEWED-HEAD: 0123456789abcdef0123456789abcdef01234567
```

- **Reads as**: APPROVE; AC1 MET, AC2 MET, STORY MET

### Changes for a Defect

A blocking `defect` makes its criterion `PARTIAL`, and the story with it; the `nit` beside it never blocks.

```text
1. defect, blocking: scripts/parse.py:31 tests the length before stripping, so `python3 scripts/parse.py blank.txt` (one space) exits 0; strip first, and add a test for a blank file.
2. test, nit: tests/test_parse.py:12 writes its file in the working directory; a temporary directory keeps the checkout clean.

| Criterion | Result | Evidence |
|---|---|---|
| AC1 | PARTIAL | the test passes, and fails on the base (`tests on base: FAILED, exit 1 (tests/test_parse.py:ParseTest.test_empty_input_exits_2)`), but a blank file exits 0: finding 1 |
| AC2 | MET | README.md:42 on the head: "An empty input file exits 2." |
| STORY | PARTIAL | a blank file still passes as content: finding 1 |

| Claim | Result | Evidence |
|---|---|---|
| Changelog: an empty input file exits 2 | MET | the AC1 test |
| Verification AC1 | MET | red commit 1a2b3c4, the base run above |
| Verification AC2 | MET | README.md:42 |

REVIEW-VERDICT: CHANGES
REVIEWED-HEAD: 89abcdef0123456789abcdef0123456789abcdef
```

- **Reads as**: CHANGES; AC1 PARTIAL, AC2 MET, STORY PARTIAL

### Changes for an Overclaim

Each criterion holds, but the changelog line claims every runtime while only one is tested: an `OVERCLAIM` row, its blocking `overclaim` finding, and a `PARTIAL` story, since the story holds in one runtime of several.

```text
1. overclaim, blocking: PR body, `## Changelog`: "every runtime's hook exits 2 on an empty file"; only the Claude Code adapter has a test (tests/test_parse.py), and the Grok Build path runs in a mock (tests/test_grok.py:20 patches the adapter); narrow the entry to Claude Code, or add a Grok Build test.

| Criterion | Result | Evidence |
|---|---|---|
| AC1 | MET | the test passes on the head; base run: `tests on base: FAILED, exit 1 (tests/test_parse.py:ParseTest.test_empty_input_exits_2)` |
| AC2 | MET | README.md:42 on the head: "An empty input file exits 2." |
| STORY | PARTIAL | it holds under Claude Code only; Grok Build is a mock: finding 1 |

| Claim | Result | Evidence |
|---|---|---|
| Changelog: every runtime's hook exits 2 on an empty file | OVERCLAIM | finding 1 |
| Verification AC1 | MET | red commit 1a2b3c4, the base run above |
| Verification AC2 | MET | README.md:42 |

REVIEW-VERDICT: CHANGES
REVIEWED-HEAD: fedcba9876543210fedcba9876543210fedcba98
```

- **Reads as**: CHANGES; AC1 MET, AC2 MET, STORY PARTIAL

### A Body-Only Round

The code holds, and the only finding is on the PR body, so the verdict carries `REVIEW-SCOPE: body`: once the body is fixed and the next verdict names the same head, this round does not count toward `max_review_iterations` (Section 3, step 4).

```text
1. overclaim, blocking: PR body, the verification row AC1 names red commit 9f8e7d6, which is no commit of the PR, and PR Hygiene's Acceptance Evidence row fails on it; name 1a2b3c4, the commit that adds the test.

| Criterion | Result | Evidence |
|---|---|---|
| AC1 | MET | the test passes on the head; base run: `tests on base: FAILED, exit 1 (tests/test_parse.py:ParseTest.test_empty_input_exits_2)` |
| AC2 | MET | README.md:42 on the head: "An empty input file exits 2." |
| STORY | MET | `python3 scripts/parse.py empty.txt` exits 2 on the head |

| Claim | Result | Evidence |
|---|---|---|
| Changelog: an empty input file exits 2 | MET | the AC1 test |
| Verification AC1 | OVERCLAIM | finding 1 |
| Verification AC2 | MET | README.md:42 |

REVIEW-SCOPE: body
REVIEW-VERDICT: CHANGES
REVIEWED-HEAD: 0123456789abcdef0123456789abcdef01234567
```

- **Reads as**: CHANGES; AC1 MET, AC2 MET, STORY MET; body only
