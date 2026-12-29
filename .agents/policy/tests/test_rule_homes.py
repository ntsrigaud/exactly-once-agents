"""Tests that each rule has one home and the other files point to it (#586).

`agent-delivery` Section 10 pairs each rule with its home and its enforcer (pstack
`skills/correct`: "keep a table in the agent instruction file that pairs each rule with what
enforces it"), and `AGENTS.md` points to it. The rules once copied into several files now live in
one: the session lifecycle in `agent-delivery` Section 9 (each role keeps a short core, its
guaranteed start-up context), the `reviewer_local_gates` conditions in Section 3 step 1, the
`pr_wait.py` exit codes in Section 4, and the release issue in `agile-workflow` Section 7.

Run: python3 -m unittest discover -s .agents/policy/tests -v
"""
import re
import unittest
from pathlib import Path

from skill_text import skill_text

REPO_ROOT = Path(__file__).resolve().parents[3]
AGENTS_DIR = REPO_ROOT / ".claude" / "agents"
TABLE = (REPO_ROOT / ".agents" / "skills" / "agent-delivery" / "references"
         / "10-rules-and-their-enforcers.md")
# The table's last part, Hook Notices and Records, split into Section 12 (#1673).
HOOK_TABLE = TABLE.with_name("12-hook-notices-and-records.md")
# Its Sessions part, split into Section 13 (#1781).
SESSION_TABLE = TABLE.with_name("13-session-rules-and-their-enforcers.md")
# A row of each part, found when the table is read across its parts.
PART_ROWS = ("One file per commit", "Every ticket is a sub-issue of its sprint issue",
             "Stop while an open issue is labelled `agents-paused`",
             "Review the exact head", "No kill by name or pattern",
             "A turn-budget warning means commit and push")
HOME = re.compile(r"`(AGENTS\.md|CLAUDE\.md|[a-z-]+)`(?: Section (\d+)|, \w+)|this section"
                  r"|the runtime adapter|`\.claude/agents/[a-z]+\.md`"
                  # A rule stated only in the command policy (the launch-start rule, #1456).
                  r"|`\.agents/policy/[a-z_]+\.py`")
ENFORCERS = ("Policy", "CI", "hook", "Merge helper", "merge helper", "Reviewer", "None",
             "Board sync", "Template Integrity")
GATES = ("Merge only what the mode delegates", "No tags", "No deletion of a remote ref",
         "No push to `dev` or `main`", "close or deprioritize a sprint ticket",
         "No infrastructure change")
# The rows whose rule moved out of Section 2 (#1854), and the home each names.
MOVED_HOMES = {
    "The sprint changelog PR changes only": "`agent-delivery` Section 14, The sprint changelog",
    "The follow-ups check requires": "`agent-delivery` Section 14, The sprint retrospective",
}
# The sections #1854 cut or filled, whose rows keep their cited numbers at the home.
CUT_SECTIONS = (2, 3, 7, 9, 14, 15)
# A number a row cites for its enforcer, held by the row's other home: #1387, the Grok Build
# capture of the stop records, by the runtime adapter.
CITED_ELSEWHERE = {"#1387"}
LIFECYCLE_POINTER = "`agent-delivery` Section 9"
LIFECYCLE_CORE = ("foreground", "180 s", "in parts", "no background work", "`kill`", "`pkill`",
                  "`killall`", "nothing you started", "template ADR 0040")


def rows(text):
    """The cells of each table row below a header row, as lists of stripped strings."""
    found = []
    for line in text.splitlines():
        if line.startswith("|") and not line.startswith("|---"):
            cells = [cell.strip() for cell in re.split(r"(?<!\\)\|", line.strip())[1:-1]]
            if cells[0] != "Rule":
                found.append(cells)
    return found


def cited(text):
    """The issue numbers (`#N`) and template ADR numbers (`ADR NNNN`) a text cites."""
    found = {f"#{number}" for number in re.findall(r"#(\d+)", text)}
    for numbers in re.findall(r"template ADRs? ((?:\d{4}(?:,? and |, )?)+)", text):
        found |= {f"ADR {number}" for number in re.findall(r"\d{4}", numbers)}
    return found


def section_file(number):
    """The reference file of `agent-delivery` Section `number`."""
    return next(TABLE.parent.glob(f"{number}-*.md"))


def section(body, heading):
    match = re.search(rf"^## {re.escape(heading)}\s*\n(.*?)(?=^## |\Z)", body,
                      re.MULTILINE | re.DOTALL)
    return None if match is None else match.group(1)


class RuleTableTest(unittest.TestCase):
    def test_each_rule_names_its_home_and_its_enforcer(self):
        text = TABLE.read_text(encoding="utf-8")
        hooks = rows(HOOK_TABLE.read_text(encoding="utf-8"))
        self.assertGreaterEqual(len(hooks), 6)
        sessions = rows(SESSION_TABLE.read_text(encoding="utf-8"))
        self.assertGreaterEqual(len(sessions), 20)
        table = rows(text) + sessions + hooks
        self.assertGreaterEqual(len(table), 70)
        for start in PART_ROWS:
            with self.subTest(row=start):
                self.assertTrue(any(cells[0].startswith(start) for cells in table), start)
        for cells in table:
            with self.subTest(rule=cells[0]):
                self.assertTrue(cells[0])
                enforcer = cells[-1]
                self.assertTrue(any(name in enforcer for name in ENFORCERS), enforcer)
                if len(cells) == 3:
                    self.assertRegex(cells[1], HOME)

    def test_the_moved_rules_name_their_new_section_and_title(self):
        # #1854 AC5: the sprint-close rules left Section 2 for Section 14.
        table = rows(TABLE.read_text(encoding="utf-8"))
        for start, home in MOVED_HOMES.items():
            with self.subTest(row=start):
                cells = [cells for cells in table if cells[0].startswith(start)]
                self.assertEqual(len(cells), 1, start)
                self.assertIn(home, cells[0][1])

    def test_each_number_a_row_cites_is_still_cited_at_its_home(self):
        # #1854 AC5: a row homed in a section the ticket cut keeps each issue and template ADR
        # number it cites at that home, so cutting history drops no rule's source.
        problems = []
        for path in (TABLE, SESSION_TABLE, HOOK_TABLE):
            for cells in rows(path.read_text(encoding="utf-8")):
                if len(cells) != 3:
                    continue
                for number in map(int, re.findall(r"`agent-delivery` Section (\d+)", cells[1])):
                    if number not in CUT_SECTIONS:
                        continue
                    held = cited(section_file(number).read_text(encoding="utf-8"))
                    for missing in sorted(cited(" ".join(cells)) - held - CITED_ELSEWHERE):
                        problems.append(f"{cells[0][:50]}: {missing} not in Section {number}")
        self.assertEqual(problems, [])

    def test_the_gates_stay_in_prose_whatever_enforces_them(self):
        text = TABLE.read_text(encoding="utf-8")
        gates = re.search(r"### Human-in-the-Loop Gates\n(.*?)(?=^### )", text,
                          re.MULTILINE | re.DOTALL).group(1)
        self.assertIn("`AGENTS.md` Section 5", gates)
        self.assertIn("except a human-in-the-loop gate", text)
        for gate in GATES:
            with self.subTest(gate=gate):
                self.assertIn(gate, gates)

    def test_the_table_names_the_repeat_check(self):
        text = TABLE.read_text(encoding="utf-8")
        self.assertIn("python3 scripts/rule_repeats.py", text)
        self.assertIn("scripts/rule_repeats_allow.json", text)

    def test_the_contract_and_the_index_point_to_the_table(self):
        agents = (REPO_ROOT / "AGENTS.md").read_text(encoding="utf-8")
        enforcement = re.search(r"^## 9\. Enforcement\n(.*?)(?=^## |\Z)", agents,
                                re.MULTILINE | re.DOTALL).group(1)
        self.assertIn("`agent-delivery` Section 10", enforcement)
        index = (REPO_ROOT / ".agents" / "skills" / "agent-delivery" / "SKILL.md").read_text(
            encoding="utf-8")
        self.assertIn("references/10-rules-and-their-enforcers.md", index)


class OneHomeTest(unittest.TestCase):
    def test_each_role_keeps_the_lifecycle_core_and_points_to_section_9(self):
        for name in ("implementer", "reviewer", "integrator", "verifier"):
            with self.subTest(agent=name):
                text = (AGENTS_DIR / f"{name}.md").read_text(encoding="utf-8")
                lifecycle = section(text, "Session Lifecycle")
                self.assertIsNotNone(lifecycle)
                self.assertIn(LIFECYCLE_POINTER, lifecycle)
                for phrase in LIFECYCLE_CORE:
                    self.assertIn(phrase, lifecycle)
                # The full paragraph lives in Section 9 only.
                self.assertNotIn("The SubagentStop hook blocks your stop once", lifecycle)
                self.assertLess(len(lifecycle.split()), 120)

    def test_the_reviewer_points_to_the_local_gates_conditions(self):
        text = (AGENTS_DIR / "reviewer.md").read_text(encoding="utf-8")
        self.assertIn("`agent-delivery` Section 3, step 1", text)
        self.assertNotIn("when all three hold", text)
        self.assertEqual(skill_text("agent-delivery").count("when all three hold"), 1)

    def test_the_reviewer_loop_points_to_the_wait_exit_codes(self):
        loop = section(skill_text("agent-delivery"), "3. The Reviewer Loop")
        self.assertIn("Section 4, Waiting for CI checks", loop)
        self.assertNotIn("`ci_timeout_minutes` / 3 calls", loop)

    def test_the_release_lifecycle_points_to_the_release_issue_rule(self):
        release = skill_text("git-orchestration")
        self.assertIn("`agile-workflow` Section 7, Release issue", release)
        self.assertNotIn("which does not close it by itself", release)

    def test_the_roles_point_to_the_overlay_rule(self):
        for name in ("implementer", "reviewer", "integrator"):
            with self.subTest(agent=name):
                text = (AGENTS_DIR / f"{name}.md").read_text(encoding="utf-8")
                self.assertNotIn("it never relaxes or overrides", text)
                self.assertIn("`agent-delivery` Section 2, Project rules per role", text)

    def test_the_adapters_point_to_the_sections_that_hold_their_rules(self):
        # #1737, #1781: the hook rows are in Sections 10 (the ask gate, the read-only
        # allowlist), 12 and 13, the Antigravity gaps in the Sessions part (Section 13), and
        # the merges and the sprint tip in Section 11, and the sprint close in Section 14 (#1854).
        pointers = {"CLAUDE.md": "how it works: `agent-delivery` Sections 10, 12 and 13 and",
                    "GEMINI.md": "(both gaps: `agent-delivery` Section 13)",
                    ".claude/commands/lead.md": "is `agent-delivery` Sections 7 to 9, 11 and 14;"}
        for name, pointer in pointers.items():
            with self.subTest(file=name):
                self.assertIn(pointer, (REPO_ROOT / name).read_text(encoding="utf-8"))

    def test_each_part_split_from_the_table_takes_its_how_to_use_it(self):
        # #1781: Section 13 continues the table as Section 12 does, with the same clause; the
        # two opening sentences differ, so the repeat check finds no repeated rule.
        openings = []
        for path in (HOOK_TABLE, SESSION_TABLE):
            with self.subTest(file=path.name):
                opening = path.read_text(encoding="utf-8").split("\n\n")[1]
                self.assertTrue(opening.startswith("This section continues the table of "
                                                   "Section 10, Rules and Their Enforcers,"))
                self.assertTrue(opening.endswith(", and its How to use it applies here."))
                openings.append(opening)
        self.assertNotEqual(openings[0], openings[1])

    def test_the_release_issue_points_to_its_branch_line_and_link(self):
        # #1737: the release row loads Section 7, not Section 3, whose step 5 alone says the
        # release issue opens with a `chore/release-<semver>` branch line and is linked.
        text = skill_text("agile-workflow")
        release = text[text.index("**Release issue**"):]
        release = release[:release.index("\n\n")]
        self.assertIn("Section 3, step 5", release)

    def test_the_implementer_reaches_moves_separate_from_edits(self):
        text = (AGENTS_DIR / "implementer.md").read_text(encoding="utf-8")
        self.assertIn("`git-orchestration` Section 2", text)


if __name__ == "__main__":
    unittest.main()
