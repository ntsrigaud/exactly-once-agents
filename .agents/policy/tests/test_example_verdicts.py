"""The example verdicts of `agent-delivery` Section 16 read as their annotations say (#1849).

Section 16 holds three or four annotated verdicts: an `APPROVE`, a `CHANGES` for a defect, a
`CHANGES` for an overclaim with a `PARTIAL` story, and a body-only `CHANGES`. Each example is the
```text block under its `###` heading, followed by a `- **Reads as**:` line: the verdict word,
then each id with the answer `table_answers` of `scripts/lib/verdicts.py` reads for it, then
`body only` when the verdict carries the `REVIEW-SCOPE: body` line. This test reads each block
with `parse`, `table_answers` and `body_only`, the readers the merge helper uses, so an example
that drifts from the reader fails here. The skill's index lists the file, and the Reviewer's
definition says to read it before writing a verdict.

Run: python3 -m unittest discover -s .agents/policy/tests -p 'test_example_verdicts.py'
"""
import re
import sys
import unittest
from pathlib import Path

from skill_text import SKILLS

REPO_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO_ROOT / "scripts"))

from lib import verdicts  # noqa: E402

EXAMPLES = SKILLS / "agent-delivery" / "references" / "16-example-verdicts.md"
INDEX = SKILLS / "agent-delivery" / "SKILL.md"
REVIEWER = REPO_ROOT / ".claude" / "agents" / "reviewer.md"
EXAMPLE = re.compile(r"^### (?P<title>[^\n]+)\n.*?^```text\n(?P<body>.*?)^```\n\n"
                     r"- \*\*Reads as\*\*: (?P<reads>[^\n]+)$", re.MULTILINE | re.DOTALL)
FINDING = re.compile(r"^\d+\. ")
TAGGED = re.compile(r"^\d+\. (defect|spec|overclaim|test|security), (blocking|nit): \S")


def examples():
    """[(title, body, word, {id: [answer]}, body only)] of each example in Section 16."""
    found = []
    for match in EXAMPLE.finditer(EXAMPLES.read_text(encoding="utf-8")):
        parts = match.group("reads").split("; ")
        answers = {}
        for pair in parts[1].split(", "):
            name, answer = pair.split(" ", 1)
            answers.setdefault(name, []).append(answer)
        found.append((match.group("title"), match.group("body"), parts[0], answers,
                      parts[2:] == ["body only"]))
    return found


class ExampleVerdictsTest(unittest.TestCase):
    def test_section_16_holds_the_four_kinds_of_example(self):
        found = examples()
        self.assertIn(len(found), (3, 4), [title for title, *_ in found])
        words = [word for _, _, word, _, _ in found]
        self.assertIn("APPROVE", words)
        changes = [(body, answers, scoped) for _, body, word, answers, scoped in found
                   if word == "CHANGES"]
        self.assertTrue(any("defect, blocking" in body for body, _, _ in changes))
        self.assertTrue(any("overclaim, blocking" in body and answers["STORY"] == ["PARTIAL"]
                            for body, answers, _ in changes))
        self.assertTrue(any(scoped for _, _, scoped in changes))

    def test_each_example_reads_as_its_annotation_states(self):
        for title, body, word, answers, scoped in examples():
            with self.subTest(example=title):
                verdict = verdicts.parse(body)
                self.assertIsNotNone(verdict)
                self.assertEqual(verdict.word, word)
                self.assertRegex(verdict.head or "", r"^[0-9a-f]{40}$")
                self.assertEqual(verdicts.table_answers(body), answers)
                self.assertEqual(verdicts.body_only(body), scoped)

    def test_each_example_answers_its_rows_from_the_strict_table(self):
        for title, body, _, answers, _ in examples():
            with self.subTest(example=title):
                rows = verdicts.table_rows(body)
                self.assertEqual([row.id for row in rows], list(answers))
                self.assertEqual(rows[-1].id, "STORY")
                self.assertTrue(all(row.evidence for row in rows))

    def test_each_finding_opens_with_its_kind_and_severity(self):
        for title, body, word, _, _ in examples():
            findings = [line for line in body.splitlines() if FINDING.match(line)]
            with self.subTest(example=title):
                self.assertEqual(bool(findings), word == "CHANGES")
                for line in findings:
                    self.assertRegex(line, TAGGED)

    def test_the_index_lists_the_file_and_the_reviewer_reads_it_before_a_verdict(self):
        listed = f"`references/{EXAMPLES.name}`" in INDEX.read_text(encoding="utf-8")
        self.assertTrue(listed, f"the agent-delivery index does not list {EXAMPLES.name}")
        step = re.search(r"^8\. (.*)$", REVIEWER.read_text(encoding="utf-8"), re.MULTILINE)
        self.assertIsNotNone(step, "reviewer.md has no step 8")
        self.assertRegex(step.group(1), r"^Read `agent-delivery` Section 16\b.*then post")


if __name__ == "__main__":
    unittest.main()
