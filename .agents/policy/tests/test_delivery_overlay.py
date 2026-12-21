"""Tests for the project delivery overlay, `docs/program/agent-delivery.md` (template ADR 0015).

The overlay is project-owned: one section per role (Lead, Implementer, Reviewer, Integrator)
holds the project's own delivery rules, and `scripts/install.sh --update` never writes it. These
tests check that every role is told to read its section: the `agent-delivery` skill for all four
roles, and each role's agent definition for its own. They also check that the skill, the role
definitions, template ADR 0015, and the installer's skeleton state the same precedence rule, and the
Reviewer reads its section from the PR's base branch, so a PR cannot set the rules it is reviewed by.

Run: python3 -m unittest discover -s .agents/policy/tests -v
"""
import re
import unittest
from pathlib import Path

from skill_text import skill_text

REPO_ROOT = Path(__file__).resolve().parents[3]
OVERLAY = "docs/program/agent-delivery.md"
SKILL = REPO_ROOT / ".agents" / "skills" / "agent-delivery" / "SKILL.md"
AGENTS_DIR = REPO_ROOT / ".claude" / "agents"
DECISIONS = REPO_ROOT / ".agents" / "decisions"
ROLES = ("Lead", "Implementer", "Reviewer", "Integrator")
DEFINITIONS = {"implementer": "Implementer", "reviewer": "Reviewer", "integrator": "Integrator"}
INSTALLER = REPO_ROOT / "scripts" / "install.sh"
PRECEDENCE = (
    "The overlay only adds rules: it never relaxes or overrides `AGENTS.md`, the template skills, "
    "the role definitions, the command policy, the merge gates, or the human-in-the-loop gates; "
    "on a conflict, the template wins."
)
BASE_READ = "git show origin/<base>:docs/program/agent-delivery.md"
OVERLAY_CHANGE_FINDING = "finding for the maintainer"


def flat(path):
    """Return a file's text with every run of whitespace collapsed to one space; a skill's
    `SKILL.md` stands for the whole skill, its index and its reference files (#583)."""
    text = (skill_text(path.parent.name) if path.name == "SKILL.md"
            else path.read_text(encoding="utf-8"))
    return " ".join(text.split())


class SkillNamesTheOverlayTest(unittest.TestCase):
    def test_the_skill_names_the_overlay_and_every_role_section(self):
        text = skill_text("agent-delivery")
        self.assertIn(OVERLAY, text)
        for role in ROLES:
            with self.subTest(role=role):
                self.assertIn(f"`## {role}`", text)

    def test_the_overlay_adds_rules_but_never_loosens_a_gate(self):
        text = skill_text("agent-delivery")
        self.assertRegex(text, r"(?i)when (that|the) file exists")
        self.assertIn(PRECEDENCE, flat(SKILL))

    def test_the_reviewer_reads_its_section_from_the_base_branch(self):
        text = flat(SKILL)
        self.assertIn(BASE_READ, text)
        self.assertIn(OVERLAY_CHANGE_FINDING, text)


@unittest.skipUnless(AGENTS_DIR.is_dir(), "project has no .claude/agents directory")
class DefinitionsNameTheirSectionTest(unittest.TestCase):
    def test_each_definition_reads_its_own_section(self):
        for name, role in DEFINITIONS.items():
            with self.subTest(agent=name):
                text = (AGENTS_DIR / f"{name}.md").read_text(encoding="utf-8")
                self.assertIn(OVERLAY, text)
                self.assertIn(f"`## {role}`", text)
                self.assertRegex(text, r"(?i)when (that|the) file exists")
                # #586: the precedence lives in agent-delivery Section 2; each role keeps its
                # short form and points there.
                role_text = flat(AGENTS_DIR / f"{name}.md")
                self.assertIn("It only adds rules; on a conflict, the template wins "
                              "(`agent-delivery` Section 2, Project rules per role).", role_text)
                self.assertNotIn(PRECEDENCE, role_text)

    def test_the_reviewer_reads_its_section_from_the_base_branch(self):
        text = flat(AGENTS_DIR / "reviewer.md")
        self.assertIn(BASE_READ, text)
        self.assertIn(OVERLAY_CHANGE_FINDING, text)


class DecisionRecordTest(unittest.TestCase):
    def test_template_adr_0015_records_the_overlay_and_is_indexed(self):
        records = list(DECISIONS.glob("0015-*.md"))
        self.assertEqual(len(records), 1, "expected exactly one template ADR 0015")
        self.assertIn(OVERLAY, records[0].read_text(encoding="utf-8"))
        index = (DECISIONS / "README.md").read_text(encoding="utf-8")
        self.assertRegex(index, rf"\|\s*0015\s*\|.*\(\./{re.escape(records[0].name)}\)")

    def test_template_adr_0015_states_the_precedence_and_the_base_branch_read(self):
        records = list(DECISIONS.glob("0015-*.md"))
        self.assertEqual(len(records), 1, "expected exactly one template ADR 0015")
        text = flat(records[0])
        self.assertIn(PRECEDENCE, text)
        self.assertIn(BASE_READ, text)
        self.assertIn(OVERLAY_CHANGE_FINDING, text)


class SkeletonPrecedenceTest(unittest.TestCase):
    def test_the_installer_skeleton_states_the_precedence(self):
        self.assertIn(PRECEDENCE, flat(INSTALLER))


if __name__ == "__main__":
    unittest.main()
