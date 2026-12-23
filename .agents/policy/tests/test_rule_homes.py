"""Tests that each rule has one home and the other files point to it (#586).

`agent-delivery` Section 10 pairs each rule with its home and its enforcer (pstack
`skills/correct`: "keep a table in the agent instruction file that pairs each rule with what
enforces it"), and `AGENTS.md` points to it. The rules once copied into several files now live in
one: the session lifecycle in `agent-delivery` Section 9 (each role keeps a short core, its
guaranteed start-up context), the `reviewer_local_gates` conditions in Section 3 step 1, the
`pr_wait.py` exit codes in Section 4, and the release issue in `agile-workflow` Section 3.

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
HOME = re.compile(r"`(AGENTS\.md|CLAUDE\.md|[a-z-]+)`(?: Section (\d+)|, \w+)|this section"
                  r"|the runtime adapter|`\.claude/agents/[a-z]+\.md`"
                  # A rule stated only in the command policy (the launch-start rule, #1456).
                  r"|`\.agents/policy/[a-z_]+\.py`")
ENFORCERS = ("Policy", "CI", "hook", "Merge helper", "merge helper", "Reviewer", "None",
             "Board sync", "Template Integrity")
GATES = ("Merge only what the mode delegates", "No tags", "No deletion of a remote ref",
         "No push to `dev` or `main`", "close or deprioritize a sprint ticket",
         "No infrastructure change")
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


def section(body, heading):
    match = re.search(rf"^## {re.escape(heading)}\s*\n(.*?)(?=^## |\Z)", body,
                      re.MULTILINE | re.DOTALL)
    return None if match is None else match.group(1)


class RuleTableTest(unittest.TestCase):
    def test_each_rule_names_its_home_and_its_enforcer(self):
        text = TABLE.read_text(encoding="utf-8")
        table = rows(text)
        self.assertGreaterEqual(len(table), 30)
        for cells in table:
            with self.subTest(rule=cells[0]):
                self.assertTrue(cells[0])
                enforcer = cells[-1]
                self.assertTrue(any(name in enforcer for name in ENFORCERS), enforcer)
                if len(cells) == 3:
                    self.assertRegex(cells[1], HOME)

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
        self.assertIn("`agile-workflow` Section 3, Release issue", release)
        self.assertNotIn("which does not close it by itself", release)

    def test_the_roles_point_to_the_overlay_rule(self):
        for name in ("implementer", "reviewer", "integrator"):
            with self.subTest(agent=name):
                text = (AGENTS_DIR / f"{name}.md").read_text(encoding="utf-8")
                self.assertNotIn("it never relaxes or overrides", text)
                self.assertIn("`agent-delivery` Section 2, Project rules per role", text)

    def test_the_implementer_reaches_moves_separate_from_edits(self):
        text = (AGENTS_DIR / "implementer.md").read_text(encoding="utf-8")
        self.assertIn("`git-orchestration` Section 2", text)


if __name__ == "__main__":
    unittest.main()
