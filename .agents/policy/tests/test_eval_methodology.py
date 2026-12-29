"""Tests for the eval methodology decision (#1836).

The template ADR `*-eval-methodology.md` in `.agents/decisions/` is the one home of the rule that
says how a Reviewer's recall and a skill's effect are measured and when an eval run is required.
These tests pin that the decisions index lists it with its title, status and date, that its
`**Status**:` line is one the `adr-management` template allows, that it has the template's
sections, and that the `quality-assessment` skill points to it by number in one line that says
when a run is required, without restating the rule.

Run: python3 -m unittest discover -s .agents/policy/tests -v
"""
import re
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
DECISIONS = REPO_ROOT / ".agents" / "decisions"
INDEX = DECISIONS / "README.md"
SKILL = REPO_ROOT / ".agents" / "skills" / "quality-assessment" / "SKILL.md"
SECTIONS = ("Context", "Decision", "Alternatives Considered", "Consequences", "Validation")


def adr_path():
    paths = sorted(DECISIONS.glob("[0-9][0-9][0-9][0-9]-eval-methodology.md"))
    if len(paths) != 1:
        raise AssertionError(f"#1836: expected one eval methodology ADR, found {paths}")
    return paths[0]


def header(path, key):
    match = re.search(rf"^\*\*{key}\*\*: (.+)$", path.read_text(encoding="utf-8"), re.MULTILINE)
    if match is None:
        raise AssertionError(f"#1836: {path.name} has no **{key}**: line")
    return match.group(1).strip()


class EvalMethodologyAdrTest(unittest.TestCase):
    def test_the_adr_status_line_is_proposed_or_accepted(self):
        status = header(adr_path(), "Status")
        self.assertRegex(status, r"^(Proposed|Accepted)\b")

    def test_the_adr_has_the_template_sections(self):
        text = adr_path().read_text(encoding="utf-8")
        for section in SECTIONS:
            with self.subTest(section=section):
                self.assertRegex(text, rf"(?m)^## {re.escape(section)}$")

    def test_the_index_row_names_the_title_status_and_date(self):
        path = adr_path()
        number = path.name[:4]
        first = path.read_text(encoding="utf-8").splitlines()[0]
        self.assertTrue(first.startswith(f"# {number}: "), f"#1836: {path.name} heading: {first}")
        title = first[len(f"# {number}: "):].strip()
        status = header(path, "Status").split(" (")[0]
        rows = [line for line in INDEX.read_text(encoding="utf-8").splitlines()
                if line.startswith(f"| {number} |")]
        self.assertEqual(len(rows), 1, f"#1836: the index needs one row for {number}")
        cells = [cell.strip() for cell in rows[0].strip("|").split("|")]
        self.assertEqual(cells, [number, f"[{title}](./{path.name})", status, header(path, "Date")])


class QualityAssessmentPointsToTheAdrTest(unittest.TestCase):
    def test_one_skill_line_names_the_adr_and_when_a_run_is_required(self):
        number = adr_path().name[:4]
        lines = [line for line in SKILL.read_text(encoding="utf-8").splitlines()
                 if f"template ADR {number}" in line]
        self.assertEqual(len(lines), 1, f"#1836: one quality-assessment line cites ADR {number}")
        line = lines[0]
        self.assertIn("eval run", line)
        self.assertIn("required", line)
        self.assertIn("role definition", line)


if __name__ == "__main__":
    unittest.main()
