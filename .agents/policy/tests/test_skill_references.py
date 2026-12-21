"""Tests for skills split into an index and reference files (#583).

`agent-delivery` and `git-orchestration` are each a short `SKILL.md` index plus one file per
section under `references/<N>-<slug>.md`, so an agent loads only the sections its step needs.
These tests check that the index lists every reference file, that each file keeps its numbered
section heading, that every "`<skill>` Section N" pointer in the shipped files still resolves,
that every reference file a shipped file names exists, that each role's definition names the
reference files of its first step, and that the Claude skill mirror copies `references/`.

Run: python3 -m unittest discover -s .agents/policy/tests -v
"""
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from skill_text import SKILLS, reference_files

REPO_ROOT = SKILLS.parents[1]
AGENTS_DIR = REPO_ROOT / ".claude" / "agents"
SPLIT = tuple(sorted(path.name for path in SKILLS.iterdir()
                     if path.is_dir() and (path / "references").is_dir()))
# An index is a short read: its frontmatter, a purpose paragraph, and one line per section.
INDEX_MAX_BYTES = 6000
# Claude Code: about 5,000 tokens re-attach after compaction (bytes / 4); single-file skills ship whole.
SINGLE_SKILL_MAX_BYTES = 20_000
INDEX_MAX_LINES = 500
# Largest reference today (minus enforcer-covered prose in roles, not sections) is ~23 KiB.
REFERENCE_MAX_BYTES = 24_000
ROLE_MAX_BYTES = 13_000
NAME = re.compile(r"^(\d+)-[a-z0-9]+(?:-[a-z0-9]+)*\.md$")
HEADING = re.compile(r"^#{2,3} (\d+)\. \S")
# "`agent-delivery` Section 7", "`agent-delivery` skill, Section 2", "`agent-delivery` Sections 2
# and 7", and the same without backticks in script docstrings.
POINTER = re.compile(r"`?(" + "|".join(SPLIT) + r")`?(?: skill)?,? Sections? (\d+)(?: and (\d+))?")
REFERENCE_PATH = re.compile(r"\.agents/skills/([a-z-]+)/references/([A-Za-z0-9._-]+\.md)")


def shipped_files():
    """The files that point agents to skill sections: the runtime contracts and the Grok Build
    adapter rule, agent definitions, skills, policy, and scripts."""
    paths = [REPO_ROOT / name for name in ("AGENTS.md", "CLAUDE.md", "GEMINI.md")]
    paths += sorted(AGENTS_DIR.glob("*.md")) if AGENTS_DIR.is_dir() else []
    grok_rules = REPO_ROOT / ".grok" / "rules"
    paths += sorted(grok_rules.glob("*.md")) if grok_rules.is_dir() else []
    paths += sorted(SKILLS.rglob("*.md"))
    paths += sorted((REPO_ROOT / ".agents" / "policy").glob("*.py"))
    paths += sorted((REPO_ROOT / "scripts").glob("*.py"))
    return [path for path in paths if path.is_file()]


def sections(skill):
    """{section number: reference file} of a split skill."""
    return {int(NAME.match(path.name).group(1)): path for path in reference_files(skill)}


def step_one(name):
    text = (AGENTS_DIR / f"{name}.md").read_text(encoding="utf-8")
    return re.search(r"^1\. (.*?)(?=^2\. )", text, re.MULTILINE | re.DOTALL).group(1)


class SkillIndexTest(unittest.TestCase):
    def test_each_split_skill_has_numbered_reference_files(self):
        for skill in SPLIT:
            files = reference_files(skill)
            with self.subTest(skill=skill):
                self.assertTrue(files, f"{skill} has no references/ files")
            for path in files:
                with self.subTest(file=f"{skill}/references/{path.name}"):
                    self.assertRegex(path.name, NAME)
            with self.subTest(skill=skill, check="numbered 1..N"):
                self.assertEqual(sorted(sections(skill)), list(range(1, len(files) + 1)))

    def test_each_reference_file_keeps_its_section_heading(self):
        for skill in SPLIT:
            for number, path in sections(skill).items():
                with self.subTest(file=f"{skill}/references/{path.name}"):
                    first = path.read_text(encoding="utf-8").splitlines()[0]
                    match = HEADING.match(first)
                    self.assertIsNotNone(match, f"first line is not a section heading: {first}")
                    self.assertEqual(int(match.group(1)), number)

    def test_the_index_lists_each_reference_file_once_and_states_no_section(self):
        for skill in SPLIT:
            index = (SKILLS / skill / "SKILL.md").read_text(encoding="utf-8")
            listed = re.findall(r"`references/([^`]+)`", index)
            with self.subTest(skill=skill):
                self.assertEqual(sorted(listed), sorted(p.name for p in reference_files(skill)))
                self.assertEqual(len(listed), len(set(listed)))
                self.assertLessEqual(len(index.encode("utf-8")), INDEX_MAX_BYTES)
                # A numbered heading in the index would make "Section N" ambiguous.
                self.assertIsNone(HEADING.search(index) or re.search(r"^#{2,3} \d+\. ", index,
                                                                     re.MULTILINE))

    def test_every_section_pointer_resolves_to_a_reference_file(self):
        known = {skill: sections(skill) for skill in SPLIT}
        for path in shipped_files():
            text = path.read_text(encoding="utf-8")
            for match in POINTER.finditer(text):
                skill = match.group(1)
                for number in filter(None, match.group(2, 3)):
                    with self.subTest(file=str(path.relative_to(REPO_ROOT)), pointer=match.group(0)):
                        self.assertIn(int(number), known[skill])

    def test_every_named_reference_file_exists(self):
        for path in shipped_files():
            for skill, name in REFERENCE_PATH.findall(path.read_text(encoding="utf-8")):
                with self.subTest(file=str(path.relative_to(REPO_ROOT)), reference=name):
                    self.assertTrue((SKILLS / skill / "references" / name).is_file())

    def test_section_7_points_to_agile_workflow_section_2_for_ownership(self):
        # #824: Section 7 step 1 cited Section 2 for ownership before Section 2 defined it.
        decomp = (SKILLS / "agile-workflow" / "references" / "2-ticket-decomposition-rule.md"
                  ).read_text(encoding="utf-8")
        self.assertIn("**Owns**:", decomp)
        self.assertIn("template ADR 0064", decomp)
        parallel = (SKILLS / "agent-delivery" / "references" /
                      "7-running-tickets-in-parallel.md").read_text(encoding="utf-8")
        lead = re.search(r"^1\. \*\*The Lead\*\*.*$", parallel, re.MULTILINE).group(0)
        self.assertIn("`agile-workflow` Section 2", lead)
        self.assertIn("Ticket ownership", lead)


class SkillSizeBudgetTest(unittest.TestCase):
    """Each skill index, reference section, and role definition stays within its byte budget (#764)."""

    def test_each_skill_index_stays_within_its_budget(self):
        for skill_dir in sorted(SKILLS.iterdir()):
            if not skill_dir.is_dir():
                continue
            index = skill_dir / "SKILL.md"
            if not index.is_file():
                continue
            text = index.read_text(encoding="utf-8")
            lines = text.count("\n") + (0 if text.endswith("\n") or not text else 1)
            size = len(text.encode("utf-8"))
            with self.subTest(skill=skill_dir.name):
                self.assertLessEqual(lines, INDEX_MAX_LINES)
                if (skill_dir / "references").is_dir():
                    self.assertLessEqual(size, INDEX_MAX_BYTES,
                                         "split skill index must stay a short section list")
                else:
                    self.assertLessEqual(size, SINGLE_SKILL_MAX_BYTES)

    def test_each_reference_file_stays_within_the_byte_budget(self):
        for skill in SPLIT:
            for path in reference_files(skill):
                with self.subTest(file=f"{skill}/references/{path.name}"):
                    self.assertLessEqual(len(path.read_bytes()), REFERENCE_MAX_BYTES)

    @unittest.skipUnless(AGENTS_DIR.is_dir(), "project has no .claude/agents directory")
    def test_each_role_definition_stays_within_the_byte_budget(self):
        for path in sorted(AGENTS_DIR.glob("*.md")):
            with self.subTest(role=path.name):
                self.assertLessEqual(len(path.read_bytes()), ROLE_MAX_BYTES)


@unittest.skipUnless(AGENTS_DIR.is_dir(), "project has no .claude/agents directory")
class RoleReadsItsReferenceFilesTest(unittest.TestCase):
    """Each role's definition names the reference files its work needs, not the whole skill."""

    def assert_names(self, text, skill, numbers):
        files = sections(skill)
        for number in numbers:
            with self.subTest(skill=skill, section=number):
                self.assertIn(f".agents/skills/{skill}/references/{files[number].name}", text)

    def test_the_implementer_names_the_commit_and_pull_request_files(self):
        text = step_one("implementer")
        self.assert_names(text, "git-orchestration", (1, 3, 5))
        self.assert_names(text, "agent-delivery", (2,))

    def test_the_integrator_names_the_acceptance_review_and_changelog_files(self):
        text = step_one("integrator")
        self.assert_names(text, "agent-delivery", (2, 5, 7))
        self.assert_names(text, "git-orchestration", (5, 6))

    def test_the_reviewer_names_the_reviewer_loop_file(self):
        text = (AGENTS_DIR / "reviewer.md").read_text(encoding="utf-8")
        intro = text.split("\n1. ", 1)[0]
        self.assert_names(intro, "agent-delivery", (3,))


class SkillMirrorTest(unittest.TestCase):
    """`scripts/sync-claude-skills.sh` mirrors a skill's subdirectories, and `--check` sees them."""

    SCRIPT = REPO_ROOT / "scripts" / "sync-claude-skills.sh"

    def sync(self, root, *args):
        return subprocess.run(["bash", str(self.SCRIPT), "--root", str(root), *args],
                              capture_output=True, text=True, timeout=60, check=False)

    @unittest.skipUnless(shutil.which("bash"), "needs bash")
    def test_the_mirror_copies_and_checks_reference_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            reference = root / ".agents" / "skills" / "demo" / "references" / "1-one.md"
            reference.parent.mkdir(parents=True)
            (reference.parents[1] / "SKILL.md").write_text("---\nname: demo\n---\n")
            reference.write_text("## 1. One\n")
            self.assertEqual(self.sync(root).returncode, 0)
            mirrored = root / ".claude" / "skills" / "demo" / "references" / "1-one.md"
            self.assertEqual(mirrored.read_text(), "## 1. One\n")
            self.assertEqual(self.sync(root, "--check").returncode, 0)
            reference.write_text("## 1. One, edited\n")
            self.assertEqual(self.sync(root, "--check").returncode, 1)


if __name__ == "__main__":
    unittest.main()
