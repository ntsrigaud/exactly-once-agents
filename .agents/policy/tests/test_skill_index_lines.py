"""Index lines that make reading a choice, one brief template, one report contract (#1857).

Each section's line in the index of a split skill (`agent-delivery`, `agile-workflow`,
`git-orchestration`, `setup`) says when to read the section, when to skip it (or which role
never needs it), and its size in whole kilobytes (1,024 bytes), ending ` <N> KB.`. A stated size
passes when it is within 20% of the file's size, or is the file's size rounded to the nearest
whole kilobyte (at least 1), since no whole number fits some small files within 20%: an ordinary
edit to a section does not force an edit to its index. Each index stays within
`INDEX_MAX_BYTES`.

`agent-delivery` Section 8 holds one brief template, in a fenced block under **The handoff
brief**, and one report contract for the four roles a Lead starts (the Implementer, the
Reviewer, the Integrator, the Researcher): 20 lines or fewer and the fields common to all.
Section 9, The hand-back, and each role definition point to that contract and state only the
fields of their own role, with no second length.

Run: python3 -m unittest discover -s .agents/policy/tests -p 'test_skill_index_lines.py'
"""
import re
import unittest

from skill_text import SKILLS, reference_files
from test_skill_references import INDEX_MAX_BYTES

INDEXED = ("agent-delivery", "agile-workflow", "git-orchestration", "setup")
KIB = 1024
SIZE_TOLERANCE = 0.2
INDEX_LINE = re.compile(r"^- Section (\d+), .*?`references/([^`]+)`(.*)$")
SIZE = re.compile(r" (\d+) KB\.$")
READ = re.compile(r"\bRead\b")
SKIP = re.compile(r"\b[Ss]kips?\b|\bnever needs?\b")
LENGTH = re.compile(r"\b\d+[ -]lines?\b")

DELIVERY = SKILLS / "agent-delivery" / "references"
AGENTS_DIR = SKILLS.parents[1] / ".claude" / "agents"
ROLES = ("implementer", "reviewer", "integrator", "researcher")
CONTRACT_POINTER = "`agent-delivery` Section 8, The report contract"
# The labels of the brief template, one per line of its fenced block, in order.
BRIEF_LABELS = ("Goal:", "Ticket:", "Branch:", "Owns:", "Gates:", "Constraints:", "Model:",
                "Report:")
# What the contract holds for every role.
CONTRACT_FIELDS = ("20 lines or fewer", "head SHA", "`Model:`", "still running", "`Gaps seen`",
                   "`Gaps seen: none`", "`agile-workflow` Section 2")
# Common fields a definition's Report section no longer restates.
COMMON_FIELDS = ("head SHA", "still running", "Gaps seen")


def index_lines(name):
    """{file name: (section number, text after the path)} of each section line of an index."""
    lines = {}
    for line in (SKILLS / name / "SKILL.md").read_text(encoding="utf-8").splitlines():
        match = INDEX_LINE.match(line)
        if match:
            lines[match.group(2)] = (int(match.group(1)), match.group(3))
    return lines


def size_ok(stated, size):
    """Whether `stated` whole kilobytes describe a file of `size` bytes."""
    nearest = max(1, round(size / KIB))
    return stated == nearest or abs(stated * KIB - size) <= SIZE_TOLERANCE * size


def size_problems(lines, sizes):
    """One line per index line whose stated size is missing or off: {file: bytes} `sizes`."""
    problems = []
    for name, (number, rest) in sorted(lines.items()):
        match = SIZE.search(rest)
        if match is None:
            problems.append(f"Section {number} ({name}): no size ending ' <N> KB.'")
        elif not size_ok(int(match.group(1)), sizes[name]):
            problems.append(f"Section {number} ({name}): states {match.group(1)} KB, the file "
                            f"holds {sizes[name]} bytes ({sizes[name] / KIB:.1f} KB)")
    return problems


def text_of(path):
    return path.read_text(encoding="utf-8")


def definition_section(name, heading):
    """The text under `## <heading>` of a role definition, up to the next `## `, or None."""
    body = text_of(AGENTS_DIR / f"{name}.md")
    match = re.search(rf"^## {re.escape(heading)}\s*\n(.*?)(?=^## |\Z)", body,
                      re.MULTILINE | re.DOTALL)
    return None if match is None else match.group(1)


class IndexLineTest(unittest.TestCase):
    """AC1: read when, skip when, and the size, on each section's line."""

    def test_each_reference_file_has_an_index_line(self):
        for name in INDEXED:
            with self.subTest(skill=name):
                self.assertEqual(sorted(index_lines(name)),
                                 sorted(path.name for path in reference_files(name)))

    def test_each_index_line_says_when_to_read_and_when_to_skip(self):
        for name in INDEXED:
            for file, (number, rest) in index_lines(name).items():
                with self.subTest(skill=name, section=number):
                    self.assertRegex(rest, READ, f"{name} Section {number} says no 'Read'")
                    self.assertRegex(rest, SKIP, f"{name} Section {number} says no 'skip' "
                                                 "or which role never needs it")

    def test_each_index_line_states_its_size_in_whole_kilobytes(self):
        for name in INDEXED:
            sizes = {path.name: len(path.read_bytes()) for path in reference_files(name)}
            with self.subTest(skill=name):
                self.assertEqual(size_problems(index_lines(name), sizes), [])

    def test_a_size_more_than_20_percent_off_is_named(self):
        lines = {"1-a.md": (1, ". Read it; skip it. 13 KB."),
                 "2-b.md": (2, ". Read it; skip it. 12 KB."),
                 "3-c.md": (3, ". Read it; skip it."),
                 "4-d.md": (4, ". Read it; skip it. 1 KB."),
                 "5-e.md": (5, ". Read it; skip it. 2 KB.")}
        sizes = {"1-a.md": 10 * KIB, "2-b.md": 10 * KIB, "3-c.md": 500, "4-d.md": 1455,
                 "5-e.md": 1455}
        problems = size_problems(lines, sizes)
        self.assertEqual(len(problems), 3, problems)
        self.assertIn("Section 1 (1-a.md): states 13 KB", problems[0])
        self.assertIn("Section 3 (3-c.md): no size", problems[1])
        self.assertIn("Section 5 (5-e.md): states 2 KB", problems[2])

    def test_each_index_stays_within_its_cap(self):
        for name in INDEXED:
            with self.subTest(skill=name):
                self.assertLessEqual(len((SKILLS / name / "SKILL.md").read_bytes()),
                                     INDEX_MAX_BYTES)


# A skip clause never hides a part another home sends that role to (PR #1920 review): each
# entry is (skill, section, a phrase the line holds, a phrase it no longer holds) and names the
# pointer that sends the role there.
SKIP_CLAUSE_PINS = (
    # integrator.md step 3 and Section 14 cite CI under Section 3 step 1's conditions.
    ("agent-delivery", 3, "The Integrator reads only step 1's conditions for citing CI",
     "The Integrator never needs it"),
    # The adapter's file-tool hook line sends a settings or hook ticket to Settings and hook
    # tickets, whose step 1 is the Implementer's.
    ("agent-delivery", 7, "Settings and hook tickets", "skip all but that part"),
    # integrator.md's first-read list and the AGENTS.md routing row "Integrate a finished
    # sprint" send the Integrator to all of Section 7: only the Implementer and the Reviewer
    # read just its parts.
    ("agent-delivery", 7, "Implementers and Reviewers read only local gates in parts",
     "Other roles"),
    # The AGENTS.md routing row "Review a pull request" loads Sections 1 and 3, and reviewer.md
    # step 5 judges single-file commits and scopes: the Reviewer, who commits nothing, reads them.
    ("git-orchestration", 1, "when reviewing a PR's commits", "Skip it when you make no commit"),
    ("git-orchestration", 3, "writing or reviewing a commit subject", "when you write neither"),
    # Section 5's PR template writes `## Changelog` in Section 6's entry style.
    ("git-orchestration", 6, "The Implementer reads only the entry style and rule 1",
     "The Implementer and the Reviewer never need it"),
    # Section 5, Outside Owns: the Reviewer judges each reason.
    ("git-orchestration", 5, "The Reviewer reads only Outside Owns", "The Reviewer never needs"),
    # Section 3 sends the Reviewer of a hotfix PR to the Hotfix Lane.
    ("git-orchestration", 9, "reviewing", None),
)


class SkipClauseTest(unittest.TestCase):
    """A skip clause names the part a role still needs instead of hiding it."""

    def test_each_pinned_line_names_the_part_its_role_needs(self):
        for skill, number, holds, dropped in SKIP_CLAUSE_PINS:
            lines = {num: rest for num, rest in index_lines(skill).values()}
            with self.subTest(skill=skill, section=number):
                self.assertIn(holds, lines[number])
                if dropped is not None:
                    self.assertNotIn(dropped, lines[number])


class BriefAndReportTest(unittest.TestCase):
    """AC2: one brief template and one report contract in Section 8, pointed to elsewhere."""

    def setUp(self):
        self.section_8 = text_of(DELIVERY / "8-sessions-per-unit-of-work.md")

    def test_section_8_holds_one_brief_template_in_a_fenced_block(self):
        blocks = re.findall(r"^ *```text\n(.*?)^ *```", self.section_8, re.MULTILINE | re.DOTALL)
        briefs = [block for block in blocks if "Goal:" in block]
        self.assertEqual(len(briefs), 1, "Section 8 needs one ```text block holding the brief")
        labels = [line.strip().split(" ", 1)[0] for line in briefs[0].splitlines()
                  if line.strip()]
        self.assertEqual([label for label in labels if label in BRIEF_LABELS],
                         list(BRIEF_LABELS))
        for phrase in ("PR", "<head sha>", "<tier> (<reason>)"):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, briefs[0])
        intro = self.section_8.split("- **The handoff brief**", 1)[1].split("```text", 1)[0]
        self.assertLess(len(intro), 1500, "the template follows the handoff brief's paragraph")

    def test_section_8_holds_one_report_contract_for_all_four_roles(self):
        contract = [line for line in self.section_8.splitlines()
                    if line.startswith("- **The report contract**")]
        self.assertEqual(len(contract), 1)
        for phrase in CONTRACT_FIELDS + ("Implementer", "Reviewer", "Integrator", "Researcher"):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, contract[0])
        self.assertEqual(LENGTH.findall(self.section_8.replace(contract[0], "")), [])

    def test_section_9_points_to_the_contract_and_sets_no_length(self):
        text = text_of(DELIVERY / "9-session-lifecycle.md")
        hand_back = re.search(r"^### The Hand-Back\n(.*?)(?=^##)", text,
                              re.MULTILINE | re.DOTALL)
        self.assertIsNotNone(hand_back, "Section 9 needs its '### The Hand-Back' part")
        self.assertIn("Section 8, The report contract", hand_back.group(1))
        self.assertEqual(LENGTH.findall(text), [])

    @unittest.skipUnless(AGENTS_DIR.is_dir(), "project has no .claude/agents directory")
    def test_each_definition_points_to_the_contract_and_states_only_its_own_fields(self):
        for name in ROLES:
            report = definition_section(name, "Report")
            with self.subTest(role=name):
                self.assertIsNotNone(report, f"{name}.md needs a '## Report' section")
                self.assertIn(CONTRACT_POINTER, report)
                self.assertEqual(LENGTH.findall(report), [])
                for field in COMMON_FIELDS:
                    self.assertNotIn(field, report)


if __name__ == "__main__":
    unittest.main()
