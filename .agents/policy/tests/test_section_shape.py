"""The shape of the `agent-delivery` sections each role loads (#1854).

Section 2, Roles, is read by every role before its first action, so it holds only what every
role needs: the Integrator's and the Lead's sprint-close rules (the sprint tip, the sprint
changelog, the sprint acceptance review, the sprint retrospective with its follow-ups check, and
the hotfix lane) live in one or two sections appended to the index, which only those roles load.
The sections an Implementer or a Reviewer reads are cut into short titled parts: no paragraph or
list item of Sections 2, 3, 7 and 9 or of the new sections is over 1,500 characters, and each has
`###` subheadings, so an agent can read one part. A long paragraph of another section is held at
its length until it is cut. The cleanup procedure is stated once, in Section 9.

Run: python3 -m unittest discover -s .agents/policy/tests -p 'test_s*.py'
"""
import re
import unittest

from skill_text import SKILLS, reference_files
from test_skill_references import section_titles

DELIVERY = SKILLS / "agent-delivery"
INDEX = DELIVERY / "SKILL.md"
# Section 2, which every role reads.
ROLES_MAX_BYTES = 9_000
# Each section the sprint-close rules move to, which only the Integrator and the Lead load.
CLOSE_MAX_BYTES = 12_000
CLOSE_MAX_SECTIONS = 2
# The titles of the sprint-close rules that leave Section 2.
CLOSE_TITLES = ("the sprint tip", "the sprint changelog", "the sprint acceptance review",
                "the sprint retrospective", "the hotfix lane")
# A paragraph, list item, or table row: one line outside a code fence (`AGENTS.md` Section 8).
PARAGRAPH_MAX_CHARS = 1_500
# The sections cut into short titled parts, besides the sprint-close sections.
SHAPED = (2, 3, 7, 9)
# Sections 3, 7 and 9 together, once the cleanup is stated once and the history cut (51,521 when
# the ticket was written). The ticket's 46,000 cannot be met without dropping rules: the limit is
# the measured size after the move, the dedupe, the history cuts, and the three clauses the
# review draft found dropped (#1854). Raised from 51,331 by #1849: Section 3 gains the tagged
# findings, the claims table, the red-on-base run and the body-only round, offset by the plain
# answer lines' rules it drops; then from 52,151 by its review: the fix round's second run, the
# test path format, and the MET row without evidence; then from 52,226 by #1850: the table
# refused at the post and its stated form, the post judged as a re-run, and `--criteria`.
LOOP_FLOW_LIFECYCLE = (3, 7, 9)
LOOP_FLOW_LIFECYCLE_MAX_BYTES = 52_857
# A paragraph over the limit in a section not cut yet, held at its length: {(file, opening
# words): characters}. It fails once it grows, and its entry goes once it is cut.
HELD = {
    ("4-waiting-for-human-feedback.md", "**Waiting for CI checks**"): 1960,
    ("4-waiting-for-human-feedback.md", "**Project review commands**"): 2166,
    ("8-sessions-per-unit-of-work.md", "- **Reviving a parked ticket"): 1636,
    ("8-sessions-per-unit-of-work.md", "  - **Routing on.**"): 1961,
    ("11-merging-and-the-sprint-tip.md", "**The Lead's pull and `git fsck`"): 1747,
    ("12-hook-notices-and-records.md", "| Each deny, each ask, and each"): 1914,
}
# A command or mode of `scripts/agents_clean.py`, stated in Section 9 only.
CLEANUP_STATEMENT = re.compile(r"agents_clean\.py --|`(?:per_pr|sprint_batch)`|`remote_cleanup`")
CLEANUP_HOME = 9


def sections():
    """{number: reference file} of `agent-delivery`."""
    return {int(path.name.split("-", 1)[0]): path for path in reference_files("agent-delivery")}


def index_line(number):
    """The index line of Section `number`."""
    for line in INDEX.read_text(encoding="utf-8").splitlines():
        if line.startswith(f"- Section {number}, "):
            return line
    return ""


def close_sections():
    """The numbers of the sections, past Section 13, that hold a sprint-close title."""
    return [number for number, path in sorted(sections().items())
            if number > 13 and set(CLOSE_TITLES) & section_titles(path)]


def paragraphs(path):
    """[(line number, line)] of each line of `path` outside a code fence."""
    found, fenced = [], False
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if line.lstrip().startswith(("```", "~~~")):
            fenced = not fenced
            continue
        if not fenced and line.strip():
            found.append((number, line))
    return found


def long_paragraphs(path, held):
    """One line per paragraph of `path` over the limit, or over the length `held` records for
    it by its opening words."""
    problems = []
    for number, line in paragraphs(path):
        limit = max([PARAGRAPH_MAX_CHARS] + [size for (name, opening), size in held.items()
                                             if name == path.name and line.startswith(opening)])
        if len(line) > limit:
            problems.append(f"{path.name}:{number}: {len(line)} characters, over {limit}: "
                            f"{line[:60]}")
    return problems


class RolesSectionTest(unittest.TestCase):
    """AC1: Section 2 holds what every role needs; the sprint-close rules move out."""

    def test_section_2_stays_under_its_budget(self):
        self.assertLessEqual(len(sections()[2].read_bytes()), ROLES_MAX_BYTES)

    def test_the_sprint_close_rules_leave_section_2(self):
        held = section_titles(sections()[2])
        for title in CLOSE_TITLES:
            with self.subTest(title=title):
                self.assertNotIn(title, held)

    def test_the_sprint_close_rules_are_in_one_or_two_new_sections(self):
        numbers = close_sections()
        self.assertTrue(numbers, "no section past 13 holds the sprint-close rules")
        self.assertLessEqual(len(numbers), CLOSE_MAX_SECTIONS)
        titles = set().union(*(section_titles(sections()[number]) for number in numbers))
        for title in CLOSE_TITLES:
            with self.subTest(title=title):
                self.assertIn(title, titles)

    def test_each_sprint_close_section_is_indexed_for_the_integrator_and_the_lead(self):
        for number in close_sections():
            with self.subTest(section=number):
                self.assertLessEqual(len(sections()[number].read_bytes()), CLOSE_MAX_BYTES)
                line = index_line(number)
                self.assertIn(f"references/{sections()[number].name}", line)
                self.assertIn("the Integrator", line)
                self.assertIn("the Lead", line)


class ShortTitledPartsTest(unittest.TestCase):
    """AC3: short paragraphs and `###` subheadings in the sections a role loads."""

    def test_no_paragraph_of_a_shaped_section_is_over_the_limit(self):
        for number in SHAPED + tuple(close_sections()):
            with self.subTest(section=number):
                self.assertEqual(long_paragraphs(sections()[number], {}), [])

    def test_each_shaped_section_has_subheadings(self):
        for number in SHAPED + tuple(close_sections()):
            text = sections()[number].read_text(encoding="utf-8")
            with self.subTest(section=number):
                self.assertRegex(text, r"(?m)^### \S")

    def test_a_long_paragraph_of_another_section_is_held_at_its_length(self):
        for number, path in sorted(sections().items()):
            if number in SHAPED or number in close_sections():
                continue
            with self.subTest(section=number):
                self.assertEqual(long_paragraphs(path, HELD), [])

    def test_each_held_paragraph_is_still_over_the_limit(self):
        # An entry whose paragraph was cut, or is gone, is removed.
        for (name, opening), size in HELD.items():
            with self.subTest(file=name, opening=opening):
                lines = [line for _, line in paragraphs(DELIVERY / "references" / name)
                         if line.startswith(opening)]
                self.assertEqual(len(lines), 1, lines)
                self.assertGreater(len(lines[0]), PARAGRAPH_MAX_CHARS)

    def test_a_paragraph_that_grows_past_its_held_length_is_named(self):
        path = sections()[4]
        held = {key: size - 1 for key, size in HELD.items() if key[0] == path.name}
        problems = long_paragraphs(path, held)
        self.assertEqual(len(problems), len(held), problems)
        self.assertIn("characters, over", problems[0])


class OneCleanupStatementTest(unittest.TestCase):
    """AC4: the cleanup's commands and modes are stated in Section 9 only."""

    def test_only_section_9_states_the_cleanup_commands_and_modes(self):
        for number, path in sorted(sections().items()):
            if number == CLEANUP_HOME:
                continue
            with self.subTest(section=number):
                found = [f"{path.name}:{line_number}" for line_number, line in paragraphs(path)
                         if CLEANUP_STATEMENT.search(line)]
                self.assertEqual(found, [])
        self.assertRegex(sections()[CLEANUP_HOME].read_text(encoding="utf-8"),
                         r"agents_clean\.py --apply")

    def test_section_7_step_6_says_when_and_points_to_section_9(self):
        text = sections()[7].read_text(encoding="utf-8")
        step = re.search(r"^6\. \*\*Cleanup\*\*(.*)$", text, re.MULTILINE)
        self.assertIsNotNone(step, "Section 7 has no step 6, Cleanup")
        self.assertIn("after each merge", step.group(1))
        self.assertIn("before the Integrator starts", step.group(1))
        self.assertIn("Section 9, One cleanup path", step.group(1))
        self.assertLessEqual(len(step.group(0)), 600)

    def test_sections_3_7_and_9_stay_under_their_budget(self):
        size = sum(len(sections()[number].read_bytes()) for number in LOOP_FLOW_LIFECYCLE)
        self.assertLessEqual(size, LOOP_FLOW_LIFECYCLE_MAX_BYTES)


if __name__ == "__main__":
    unittest.main()
