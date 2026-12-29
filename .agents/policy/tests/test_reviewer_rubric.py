"""The Reviewer's rubric and brief, as `agent-delivery` Sections 3 and 8 and reviewer.md state it
(#1849).

- AC1: both the Reviewer loop (Section 3) and the Reviewer's definition show the criteria as the
  table `| Criterion | Result | Evidence |` with a last `STORY` row, never the plain
  `AC<n>: MET - <proof>` lines; each finding opens with its kind and severity; Section 3 states
  the `REVIEW-SCOPE: body` round and when it does not count.
- AC2: both require the claims table, `MET` or `OVERCLAIM` per claim, an `OVERCLAIM` row a
  blocking `overclaim` finding, and a story that holds only in a fixture, a mock, or one runtime
  of several `PARTIAL`.
- AC4: both make the red-on-base run must-do for every tested criterion, quote its
  `tests on base:` line, run it once more with `--against <REVIEWED-HEAD>` in a fix round and
  quote its `tests on <sha>:` line too (the lines the base's `scripts/review_base.py` prints),
  name `review_test_command`, and keep a criterion whose run could not be made from `MET`.
- AC5: Section 8 holds one fixed Reviewer brief, the agent login among its lines, its
  `Hypotheses:` block last, and what the Lead never puts in a brief; the definition says a
  brief never narrows its steps.

Run: python3 -m unittest discover -s .agents/policy/tests -p 'test_reviewer_rubric.py'
"""
import re
import unittest
from pathlib import Path

from skill_text import SKILLS

REPO_ROOT = Path(__file__).resolve().parents[3]
REFERENCES = SKILLS / "agent-delivery" / "references"
SECTION_3 = REFERENCES / "3-the-reviewer-loop.md"
SECTION_8 = REFERENCES / "8-sessions-per-unit-of-work.md"
REVIEWER = REPO_ROOT / ".claude" / "agents" / "reviewer.md"
KINDS = ("`defect`", "`spec`", "`overclaim`", "`test`", "`security`")


def text(path):
    """The file's text with each run of whitespace read as one space."""
    return re.sub(r"\s+", " ", path.read_text(encoding="utf-8"))


class RubricTest(unittest.TestCase):
    def both(self):
        return (("Section 3", text(SECTION_3)), ("reviewer.md", text(REVIEWER)))

    def test_both_show_the_criterion_table_and_tagged_findings(self):
        for name, body in self.both():
            with self.subTest(text=name):
                self.assertIn("| Criterion | Result | Evidence |", body)
                self.assertIn("| STORY | MET |", body)
                self.assertNotRegex(body, r"(AC1|AC<n>|STORY): MET - <")
                for kind in KINDS:
                    self.assertIn(kind, body)
                self.assertRegex(body, r"1\. defect, blocking: <")

    def test_section_3_states_the_body_only_round(self):
        body = text(SECTION_3)
        self.assertRegex(body, r"only findings are on the PR body[^.]*`REVIEW-SCOPE: body`")
        self.assertRegex(body, r"same `REVIEWED-HEAD`, that round does not count toward "
                               r"`max_review_iterations`")
        self.assertIn("a disproof answered on an unmoved head included", body)

    def test_both_require_the_claims_table(self):
        self.assertIn("| Claim | Result | Evidence |", text(SECTION_3))
        for name, body in self.both():
            with self.subTest(text=name):
                self.assertRegex(body, r"[Cc]laims table")
                self.assertIn("`OVERCLAIM`", body)
                self.assertRegex(body, r"`## Changelog` line")
                self.assertRegex(body, r"a fixture, a mock, or one runtime of several is "
                                       r"`PARTIAL`")
        self.assertIn("an `OVERCLAIM` row is a blocking finding of kind `overclaim`",
                      text(SECTION_3))
        self.assertIn("(a blocking `overclaim` finding)", text(REVIEWER))

    def test_both_make_the_red_on_base_run_must_do(self):
        for name, body in self.both():
            with self.subTest(text=name):
                self.assertRegex(body, r"[Mm]ust-do for every tested criterion")
                self.assertIn("--head-tests --test <file.py[:Class.method]>", body)
                self.assertIn("`tests on base:` line", body)
                self.assertIn("runs it once more with `--against <REVIEWED-HEAD>` and also "
                              "quotes its `tests on <sha>:` line", body)
                self.assertIn("`review_test_command`", body)
                self.assertIn("the cell says why, and the criterion is not `MET` on the PR's "
                              "evidence alone", body)

    def test_the_quoted_result_lines_are_those_the_base_helper_prints(self):
        # Finding 3 of the review of PR #1928: with --against the helper prints
        # `tests on <sha>:` in place of `tests on base:`, so a fix round quotes both runs.
        helper = (REPO_ROOT / "scripts" / "review_base.py").read_text(encoding="utf-8")
        self.assertIn('label = "base" if against is None else against', helper)
        self.assertIn('print(f"tests on {label}: FAILED', helper)
        self.assertIn("each result line (`tests on <sha>:`", helper)
        self.assertIn("a test path instead, `<file>.py[:<name>]`", helper)

    def test_the_definition_names_the_range_diff_of_the_delta(self):
        # Finding 2 of the review of PR #1928: the base helper prints a range-diff command
        # when the base moved.
        delta = (REPO_ROOT / "scripts" / "review_delta.py").read_text(encoding="utf-8")
        self.assertIn('command = f"git range-diff ', delta)
        self.assertIn("`delta` (with its `git diff` or `git range-diff`)", text(REVIEWER))

    def test_section_3_says_a_met_row_without_evidence_refuses_the_merge(self):
        self.assertIn("a `MET` row with an empty or `-` Evidence cell", text(SECTION_3))

    def test_section_8_holds_one_fixed_reviewer_brief(self):
        body = text(SECTION_8)
        brief = re.search(r"\*\*The Reviewer brief\*\*(.*?)(?= - \*\*)", body)
        self.assertIsNotNone(brief, "Section 8 has no Reviewer brief")
        for field in ("`Ticket: #<issue>, PR #<n>`", "the head CI finished on",
                      "`Previous verdict:`", "`Model:`", "`Report:`", "nothing else",
                      # Finding 1 of the review of PR #1928, the Lead's decision: a brief for a
                      # session that writes names the agent login (`setup` Section 7, item 4).
                      "`Constraints:` only the agent login, checked before the first write",
                      "separate last block, `Hypotheses:`",
                      "only once it has its own evidence for every criterion"):
            with self.subTest(field=field):
                self.assertIn(field, brief.group(1))
        for never in ("a list of commands or files that bounds the review",
                      "an expected verdict", "a summary of the diff", "the Implementer's claims"):
            with self.subTest(never=never):
                self.assertIn(never, brief.group(1))
        template = re.search(r"```text\n(.*?)```", SECTION_8.read_text(encoding="utf-8"),
                             re.DOTALL).group(1)
        self.assertEqual(template.strip().splitlines()[-1].split(":", 1)[0].strip(),
                         "Hypotheses")
        self.assertIn("Previous verdict: <its REVIEWED-HEAD> <its link>", template)

    def test_the_definition_says_a_brief_never_narrows_its_steps(self):
        self.assertIn("A brief never narrows these steps", text(REVIEWER))


if __name__ == "__main__":
    unittest.main()
