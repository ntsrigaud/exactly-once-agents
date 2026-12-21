"""A skill's `requires:` frontmatter key names the sections it loads first (#714).

A project skill or overlay companion that extends a template skill used to point to it only in
prose, and a model that read it could treat it as complete. The optional `requires:` key, stated
in `AGENTS.md` Section 2, lists what the skill builds on, and the skill's body opens with the line
rendered from it (`Load first: agent-delivery Section 1`). The check lives in `skill_requires.py`
and ships with `.agents/policy`, so it runs in every project's CI, where project skills exist.

The author writes the line in `.agents/skills/<name>/SKILL.md` itself, so every runtime that
reads `.agents/skills/` directly sees it, and the Claude mirror carries it because
`scripts/sync-claude-skills.sh --check` fails on any difference. These tests fail when the line is
missing or differs from the key, when an entry names a skill or section that does not exist, and
when a skill that is not a template skill cites "`<skill>` Section N" of another skill without
listing it. A skill without the key, or with an empty list, and without a `Load first:` line is
not affected.

Template skills are exempt from the citation rule, though a template skill that declares the key
is held to the other two. They are installed and updated together as one set, so every section
one cites is present, and `test_skill_references.py` checks that those pointers resolve. Their
citations are pointers to read when a step applies; requiring each one would load most of the
template up front, against loading skills on demand (`AGENTS.md` Section 2). Which skills are
template skills comes from the manifest or git, never from the directory (`skill_requires.py`).

Run: python3 -m unittest discover -s .agents/policy/tests -p 'test_skill_requires.py'
"""
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from skill_requires import (REPO_ROOT, first_line, load_first_line, requires,
                            requires_problems, split_frontmatter, template_skills)
from skill_text import SKILLS

SYNC = REPO_ROOT / "scripts" / "sync-claude-skills.sh"
TEMPLATE_SKILLS = template_skills()


def write_skill(skills, name, frontmatter, body):
    (skills / name).mkdir(parents=True, exist_ok=True)
    text = f"---\nname: {name}\ndescription: A project skill.\n{frontmatter}---\n\n{body}\n"
    (skills / name / "SKILL.md").write_text(text, encoding="utf-8")


class RepositorySkillsTest(unittest.TestCase):
    def test_every_skill_agrees_with_its_requires_key(self):
        self.assertEqual(requires_problems(SKILLS, TEMPLATE_SKILLS), [])


class ParseTest(unittest.TestCase):
    def test_flow_and_block_lists_are_read(self):
        self.assertEqual(requires("name: x\nrequires: [agent-delivery/1, agile-workflow]"),
                         ["agent-delivery/1", "agile-workflow"])
        self.assertEqual(requires("requires:\n  - agent-delivery/1\n  - tdd-discipline\nx: y"),
                         ["agent-delivery/1", "tdd-discipline"])

    def test_quoted_entries_are_unquoted(self):
        self.assertEqual(requires('requires: ["agent-delivery/1", \'agile-workflow\']'),
                         ["agent-delivery/1", "agile-workflow"])
        self.assertEqual(requires('requires:\n  - "agent-delivery/1"'), ["agent-delivery/1"])

    def test_an_empty_list_has_no_entries(self):
        self.assertEqual(requires("requires: []"), [])
        self.assertEqual(requires("requires:\nname: x"), [])

    def test_a_skill_without_the_key_has_none(self):
        self.assertIsNone(requires("name: x\ndescription: y"))

    def test_the_line_names_each_entry_in_order(self):
        entries = ["agent-delivery/1", "agile-workflow/3", "tdd-discipline"]
        self.assertEqual(load_first_line(entries),
                         "Load first: agent-delivery Section 1, agile-workflow Section 3, "
                         "tdd-discipline")


class TemplateSkillsTest(unittest.TestCase):
    """The template set comes from the manifest or git, not from the skills directory."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.skills = self.root / ".agents" / "skills"
        write_skill(self.skills, "agile-workflow", "", "## 3. Planning\n\nPlan.")
        write_skill(self.skills, "project-delivery", "", "Plan per `agile-workflow` Section 3.")

    def tearDown(self):
        self.tmp.cleanup()

    def test_a_project_skill_is_not_in_the_manifest_set_and_is_checked(self):
        manifest = {"files": {".agents/skills/agile-workflow/SKILL.md": "0" * 64,
                              ".agents/policy/policy.py": "0" * 64}}
        (self.root / ".agents" / "template-manifest.json").write_text(json.dumps(manifest))
        template = template_skills(self.root)
        self.assertEqual(template, {"agile-workflow"})
        self.assertEqual(requires_problems(self.skills, template),
                         ["project-delivery: cites agile-workflow Section 3 without requires: "
                          "agile-workflow/3"])

    def test_an_untracked_skill_in_the_template_is_checked(self):
        (self.root / "components" / "project-sync").mkdir(parents=True)
        git = ["git", "-C", str(self.root)]
        subprocess.run(git + ["init", "-q"], check=True)
        subprocess.run(git + ["add", ".agents/skills/agile-workflow/SKILL.md"], check=True)
        template = template_skills(self.root)
        self.assertEqual(template, {"agile-workflow"})
        self.assertIn("project-delivery: cites agile-workflow Section 3",
                      " | ".join(requires_problems(self.skills, template)))

    def test_a_project_without_a_manifest_is_an_error(self):
        with self.assertRaisesRegex(FileNotFoundError, "template-manifest.json is missing"):
            template_skills(self.root)

    def test_the_template_set_holds_the_tracked_skills(self):
        self.assertIn("agent-delivery", TEMPLATE_SKILLS)
        self.assertNotIn("comfyui-workflow", TEMPLATE_SKILLS)


class RequiresCheckTest(unittest.TestCase):
    """The acceptance criteria of #714, on a copy of the skills plus one project skill."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.skills = self.root / ".agents" / "skills"
        shutil.copytree(SKILLS, self.skills)

    def tearDown(self):
        self.tmp.cleanup()

    def problems(self):
        return " | ".join(requires_problems(self.skills, TEMPLATE_SKILLS))

    def test_a_matching_line_passes_and_reaches_the_mirror(self):
        write_skill(self.skills, "project-delivery", "requires: [agent-delivery/1]\n",
                    "Load first: agent-delivery Section 1\n\nRead `agent-delivery` Section 1.")
        self.assertEqual(self.problems(), "")
        subprocess.run([str(SYNC), "--root", str(self.root)], check=True, capture_output=True)
        mirror = self.root / ".claude" / "skills"
        _, body = split_frontmatter((mirror / "project-delivery" / "SKILL.md").read_text(encoding="utf-8"))
        self.assertEqual(first_line(body), "Load first: agent-delivery Section 1")
        self.assertEqual(requires_problems(mirror, TEMPLATE_SKILLS), [])

    def test_a_quoted_entry_passes(self):
        write_skill(self.skills, "project-delivery", 'requires: ["agent-delivery/1"]\n',
                    "Load first: agent-delivery Section 1\n\nRead `agent-delivery` Section 1.")
        self.assertEqual(self.problems(), "")

    def test_an_empty_list_requires_no_line(self):
        write_skill(self.skills, "project-notes", "requires: []\n", "Notes.")
        self.assertEqual(self.problems(), "")

    def test_a_missing_line_fails(self):
        write_skill(self.skills, "project-delivery", "requires: [agent-delivery/1]\n", "Body.")
        self.assertIn("project-delivery: body must open with 'Load first: agent-delivery "
                      "Section 1', found 'Body.'", self.problems())

    def test_a_differing_line_fails(self):
        write_skill(self.skills, "project-delivery", "requires: [agent-delivery/1]\n",
                    "Load first: agent-delivery Section 2\n\nBody.")
        self.assertIn("found 'Load first: agent-delivery Section 2'", self.problems())

    def test_a_line_without_entries_fails(self):
        write_skill(self.skills, "project-delivery", "", "Load first: agent-delivery Section 1")
        write_skill(self.skills, "project-notes", "requires: []\n",
                    "Load first: agent-delivery Section 1")
        problems = self.problems()
        self.assertIn("project-delivery: 'Load first: agent-delivery Section 1' without "
                      "requires: entries", problems)
        self.assertIn("project-notes: 'Load first: agent-delivery Section 1' without "
                      "requires: entries", problems)

    def test_a_cited_section_missing_from_requires_fails(self):
        write_skill(self.skills, "project-delivery", "requires: [agent-delivery/1]\n",
                    "Load first: agent-delivery Section 1\n\nPlan per `agile-workflow` Section 3.")
        self.assertIn("project-delivery: cites agile-workflow Section 3 without requires: "
                      "agile-workflow/3", self.problems())

    def test_a_cited_section_in_a_reference_file_counts(self):
        write_skill(self.skills, "project-delivery", "", "Body.")
        references = self.skills / "project-delivery" / "references"
        references.mkdir()
        (references / "1-plan.md").write_text(
            "## 1. Plan\n\nSee `agent-delivery` Sections 1 and 7.", encoding="utf-8")
        problems = self.problems()
        self.assertIn("cites agent-delivery Section 1", problems)
        self.assertIn("cites agent-delivery Section 7", problems)

    def test_a_whole_skill_entry_covers_its_sections(self):
        write_skill(self.skills, "project-delivery", "requires: [agile-workflow]\n",
                    "Load first: agile-workflow\n\nPlan per `agile-workflow` Section 3.")
        self.assertEqual(self.problems(), "")

    def test_an_entry_naming_a_missing_skill_fails(self):
        write_skill(self.skills, "project-delivery", "requires: [sprint-magic/1]\n",
                    "Load first: sprint-magic Section 1")
        self.assertIn("project-delivery: requires sprint-magic/1: no skill sprint-magic",
                      self.problems())

    def test_an_entry_naming_a_missing_section_fails(self):
        write_skill(self.skills, "project-delivery",
                    "requires: [agent-delivery/99, agile-workflow/9]\n",
                    "Load first: agent-delivery Section 99, agile-workflow Section 9")
        problems = self.problems()
        self.assertIn("requires agent-delivery/99: no agent-delivery Section 99", problems)
        self.assertIn("requires agile-workflow/9: no agile-workflow Section 9", problems)

    def test_a_malformed_entry_fails(self):
        write_skill(self.skills, "project-delivery", "requires: [Agent Delivery]\n",
                    "Load first: Agent Delivery")
        self.assertIn("requires Agent Delivery: not <skill> or <skill>/<section>", self.problems())

    def test_a_skill_without_the_key_is_unaffected(self):
        write_skill(self.skills, "project-notes", "", "Notes on `agile-workflow` usage.")
        self.assertEqual(self.problems(), "")

    def test_template_skills_are_exempt_from_the_citation_rule_only(self):
        skill = self.skills / "tdd-discipline" / "SKILL.md"
        frontmatter, body = split_frontmatter(skill.read_text(encoding="utf-8"))
        skill.write_text(f"---\n{frontmatter}\nrequires: [agent-delivery/99]\n---\n{body}",
                         encoding="utf-8")
        problems = self.problems()
        self.assertIn("tdd-discipline: body must open with", problems)
        self.assertIn("requires agent-delivery/99: no agent-delivery Section 99", problems)
        self.assertNotIn("tdd-discipline: cites", problems)


if __name__ == "__main__":
    unittest.main()
