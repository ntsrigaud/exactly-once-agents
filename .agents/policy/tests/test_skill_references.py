"""Tests for skills split into an index and reference files (#583).

`agent-delivery` and `git-orchestration` are each a short `SKILL.md` index plus one file per
section under `references/<N>-<slug>.md`, so an agent loads only the sections its step needs.
These tests check that the index lists every reference file, that each file keeps its numbered
section heading, that every "`<skill>` Section N" pointer in the shipped files still resolves,
that every reference file a shipped file names exists, that each role's definition names the
reference files of its first step, that each reference file stays under its split margin
(#1673), and that the Claude skill mirror copies `references/`.

A titled pointer, "`<skill>` Section N, <Title>", must also name a title of Section N (#1168).
The title follows the ", " after the number, starts with a capital letter, and ends before the
first `,` `;` `:` `(` `)` `|` `"`, a period that ends a sentence, or the line end; a trailing
"step N" or "item N" is not part of it. A section's titles are its level 2 to 4 headings,
without their `N.` number, and its bold lead-ins (`**Hotfix lane**` at the start of a line or
list item), outside code fences. A heading or a bold lead-in matches the title without regard
to case or a closing period, colon, or parenthesis group. When the title is missing, the
failure names the pointing file, its line, the pointer, and the sections of the skill that hold
the title. An untitled pointer ("Section 7, item 4", "Section 9 (#585)") is checked by its
number only.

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
# The hard cap of a reference section. Largest reference before the #1673 split was ~23 KiB.
REFERENCE_MAX_BYTES = 24_000
# The split margin (#1673): a section over it fails, naming the split route, so the next rule
# still fits under the hard cap once the section is split.
REFERENCE_SPLIT_BYTES = 22_000
SPLIT_ROUTE = ("split it: move whole paragraphs, unchanged, into a new section appended to the "
               "skill's index, and point each moved rule's `Section N` pointers to it "
               "(`agent-task-state` Section 7, Splitting a Skill Section)")
# A section already over the margin when the margin came, held at its size until it is split:
# it fails once it grows, and its entry goes once it is back under the margin.
SPLIT_MARGIN_HELD = {}
# `agent-delivery` Section 7, the parallel flow, and Section 11, the merges and the sprint tip,
# split from it (#1673).
PARALLEL_FLOW_MAX_BYTES = 20_000
# `agent-delivery` Section 10, the rules table, and Section 13, its Sessions part split from it
# along its tables (#1781).
RULES_TABLE_MAX_BYTES = 18_000
# `agile-workflow` Section 3, which the delivery preflight loads, and Section 7, the release,
# hotfix and board rules split from it (#1737).
PREFLIGHT_SECTION_MAX_BYTES = 14_000
PREFLIGHT_KEPT = ("**Every PR has its own issue**", "**Milestones**", "When starting a sprint:",
                  "**A ticket added to a running sprint**", "Capacity rule:")
RELEASE_MOVED = ("patch sprints", "hotfix lane", "release issue", "board status flow",
                 "automation")
ROLE_MAX_BYTES = 13_000
NAME = re.compile(r"^(\d+)-[a-z0-9]+(?:-[a-z0-9]+)*\.md$")
HEADING = re.compile(r"^#{2,3} (\d+)\. \S")
# "`agent-delivery` Section 7", "`agent-delivery` skill, Section 2", "`agent-delivery` Sections 2
# and 7", and the same without backticks in script docstrings.
POINTER = re.compile(r"`?(" + "|".join(SPLIT) + r")`?(?: skill)?,? Sections? (\d+)(?: and (\d+))?")
REFERENCE_PATH = re.compile(r"\.agents/skills/([a-z-]+)/references/([A-Za-z0-9._-]+\.md)")
# The title of a pointer: after ", ", it starts with a capital and ends before the first
# `,` `;` `:` `(` `)` `|` `"`, a period that ends a sentence, or the line end.
POINTER_TITLE = re.compile(r", ([A-Z][^,;:()|\"\n]*?)\s*(?=\.\s|\.$|[,;:()|\"\n]|\\n|$)",
                           re.MULTILINE)
# A trailing "step N" or "item N" names a place in the titled part, not the title.
TITLE_PLACE = re.compile(r"\s+(?:step|item)\s+\d+$")
TITLE_HEADING = re.compile(r"^#{2,4} (?:\d+\. )?(.+)$")
TITLE_LEAD_IN = re.compile(r"^\s*(?:[-*] |\d+\. |\| )?\*\*(.+?)\*\*")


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


def sections(skill, skills=SKILLS):
    """{section number: reference file} of a split skill."""
    return {int(NAME.match(path.name).group(1)): path for path in reference_files(skill, skills)}


def normal_title(title):
    """A title compared without case, a closing parenthesis group, or a closing period or colon."""
    title = re.sub(r"\s*\([^()]*\)\s*$", "", title.strip())
    return title.rstrip(".:").strip().casefold()


def section_titles(path):
    """The normalised titles of a reference file: its level 2 to 4 headings, without their
    `N.` number, and its bold lead-ins; lines inside a code fence hold none."""
    titles, fenced = set(), False
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.lstrip().startswith("```"):
            fenced = not fenced
            continue
        match = None if fenced else TITLE_HEADING.match(line) or TITLE_LEAD_IN.match(line)
        if match:
            titles.add(normal_title(match.group(1)))
    return titles


def title_problems(paths, root, skills=SKILLS):
    """One line per titled pointer of `paths` whose section lacks its title, naming the file
    (relative to `root`), its line, the pointer, and the sections of the skill that hold it."""
    titles = {}
    problems = []
    for path in paths:
        text = path.read_text(encoding="utf-8")
        for match in POINTER.finditer(text):
            found = POINTER_TITLE.match(text, match.end())
            skill = match.group(1)
            if not found:
                continue
            if skill not in titles:
                titles[skill] = {number: section_titles(file)
                                 for number, file in sections(skill, skills).items()}
            title = TITLE_PLACE.sub("", found.group(1))
            numbers = [int(number) for number in filter(None, match.group(2, 3))]
            if not titles[skill] or any(normal_title(title) in titles[skill].get(number, ())
                                        for number in numbers):
                continue
            holders = [number for number, held in sorted(titles[skill].items())
                       if normal_title(title) in held]
            where = (f"found in Section {', '.join(map(str, holders))}" if holders
                     else f"found in no section of {skill}")
            line = text.count("\n", 0, match.start()) + 1
            problems.append(f'{path.relative_to(root).as_posix()}:{line}: "{match.group(0)}, '
                            f'{title}" names a title its section lacks ({where})')
    return problems


def over_split_margin(paths, root, held=None):
    """One line per reference file of `paths` over `REFERENCE_SPLIT_BYTES`, or over the size
    `held` records for it, naming the file (relative to `root`), its size, and the split route."""
    held = SPLIT_MARGIN_HELD if held is None else held
    problems = []
    for path in paths:
        name = path.relative_to(root).as_posix()
        size = len(path.read_bytes())
        limit = max(REFERENCE_SPLIT_BYTES, held.get(name, 0))
        if size > limit:
            problems.append(f"{name} is {size} bytes, over the split margin of {limit} "
                            f"(hard cap {REFERENCE_MAX_BYTES}): {SPLIT_ROUTE}")
    return problems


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


def write(root, name, text):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


class SectionPointerTitleTest(unittest.TestCase):
    """A pointer "`<skill>` Section N, <Title>" fails when Section N lacks that title (#1168)."""

    ISSUE_DRAFTING = "### 7. Issue Drafting\n\n- Assign suitable labels.\n"
    # #1066 sent readers to Section 7 for the assignee and project rule, which it lacked (#1155).
    POINTING = ("Line one.\nA follow-up issue takes the labels, assignee and project "
                "(`git-orchestration` Section 7, Issue assignee and project).\n")

    def fixture(self, root):
        skills = root / ".agents" / "skills"
        write(root, ".agents/skills/git-orchestration/references/7-issue-drafting.md",
              self.ISSUE_DRAFTING)
        return skills, write(root, "docs/pointing.md", self.POINTING)

    def test_a_pointer_whose_title_its_section_lacks_names_the_file_line_and_pointer(self):
        # AC1
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            skills = root / ".agents" / "skills"
            write(root, ".agents/skills/agent-delivery/references/9-session-lifecycle.md",
                  "## 9. Session Lifecycle\n\n**Locks**: a lock.\n")
            pointing = write(root, "AGENTS.md", "x\ny\nSee `agent-delivery` Section 9, "
                             "Output that survives the worktree; then go on.\n")
            problems = title_problems([pointing], root, skills)
        self.assertEqual(len(problems), 1, problems)
        self.assertIn("AGENTS.md:3:", problems[0])
        self.assertIn("`agent-delivery` Section 9, Output that survives the worktree",
                      problems[0])

    def test_the_1066_pointer_is_reported_until_section_7_holds_its_title(self):
        # AC2
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            skills, pointing = self.fixture(root)
            before = title_problems([pointing], root, skills)
            write(root, ".agents/skills/git-orchestration/references/7-issue-drafting.md",
                  self.ISSUE_DRAFTING + "- **Issue assignee and project**: every issue gets "
                  "an assignee and the project.\n")
            after = title_problems([pointing], root, skills)
        self.assertEqual(len(before), 1, before)
        self.assertIn("docs/pointing.md:2:", before[0])
        self.assertIn("`git-orchestration` Section 7, Issue assignee and project", before[0])
        self.assertEqual(after, [])

    def test_every_titled_pointer_in_the_shipped_files_resolves(self):
        # AC3
        self.assertEqual(title_problems(shipped_files(), REPO_ROOT), [])

    def test_a_title_found_in_another_section_of_the_skill_names_that_section(self):
        # AC4
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            skills, pointing = self.fixture(root)
            write(root, ".agents/skills/git-orchestration/references/5-pull-requests.md",
                  "### 5. Pull Requests\n\n#### Issue Assignee and Project\n")
            moved = title_problems([pointing], root, skills)
            write(root, ".agents/skills/git-orchestration/references/5-pull-requests.md",
                  "### 5. Pull Requests\n")
            lost = title_problems([pointing], root, skills)
        self.assertEqual(len(moved), 1, moved)
        self.assertIn("found in Section 5", moved[0])
        self.assertEqual(len(lost), 1, lost)
        self.assertIn("found in no section of git-orchestration", lost[0])

    def test_case_a_closing_period_and_a_trailing_parenthesis_do_not_count(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            skills = root / ".agents" / "skills"
            write(root, ".agents/skills/git-orchestration/references/9-hotfix-lane.md",
                  "### 9. Hotfix Lane (template ADR 0043)\n\n"
                  "- **No hard wrapping (web-rendered Markdown)**: one line.\n"
                  "1. **The sprint tip.** It moves.\n"
                  "```\n## Fenced Heading\n```\n")
            pointing = write(root, "x.py", '"""git-orchestration Section 9, Hotfix lane step 2.\n'
                             "`git-orchestration` Section 9, No Hard Wrapping)\n"
                             "`git-orchestration` Section 9, The sprint tip.\n"
                             "`git-orchestration` Section 9, Fenced Heading\n")
            problems = title_problems([pointing], root, skills)
        self.assertEqual(len(problems), 1, problems)
        self.assertIn("x.py:4:", problems[0])

    def test_an_untitled_pointer_is_checked_by_its_number_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            skills, _ = self.fixture(root)
            pointing = write(root, "y.md", "(`git-orchestration` Section 7, item 4) and "
                             "(`git-orchestration` Section 7, #457) and `git-orchestration` "
                             "Sections 7 and 8, `agent-delivery` Section 7.\n")
            self.assertEqual(title_problems([pointing], root, skills), [])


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

    def test_each_reference_file_stays_within_the_split_margin(self):
        # #1673 AC3: a section near the hard cap fails early, with the route to split it.
        paths = [path for skill in SPLIT for path in reference_files(skill)]
        self.assertEqual(over_split_margin(paths, REPO_ROOT), [])

    def test_a_held_section_is_still_over_the_margin(self):
        # An entry of a section split since, or under the margin again, is removed.
        for name, size in SPLIT_MARGIN_HELD.items():
            with self.subTest(file=name):
                path = REPO_ROOT / name
                if path.is_file():
                    self.assertGreater(len(path.read_bytes()), REFERENCE_SPLIT_BYTES)
                    self.assertLessEqual(len(path.read_bytes()), size)

    def test_a_reference_over_the_split_margin_is_named_with_its_size_and_route(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            near = root / "references" / "7-near.md"
            near.parent.mkdir()
            near.write_bytes(b"x" * (REFERENCE_SPLIT_BYTES + 1))
            (root / "references" / "8-fits.md").write_bytes(b"x" * REFERENCE_SPLIT_BYTES)
            held = root / "references" / "9-held.md"
            held.write_bytes(b"x" * (REFERENCE_SPLIT_BYTES + 10))
            paths = sorted(near.parent.glob("*.md"))
            problems = over_split_margin(paths, root,
                                         {"references/9-held.md": REFERENCE_SPLIT_BYTES + 10})
            grown = over_split_margin(paths, root,
                                      {"references/9-held.md": REFERENCE_SPLIT_BYTES + 9})
        self.assertEqual(len(problems), 1, problems)
        self.assertIn(f"references/7-near.md is {REFERENCE_SPLIT_BYTES + 1} bytes", problems[0])
        self.assertIn(SPLIT_ROUTE, problems[0])
        self.assertEqual(len(grown), 2, grown)
        self.assertIn(f"references/9-held.md is {REFERENCE_SPLIT_BYTES + 10} bytes", grown[1])

    def test_the_parallel_flow_and_its_merge_section_stay_under_their_budget(self):
        # #1673 AC1: Section 7 is split into the parallel flow and Section 11, the merges and
        # the sprint tip, each at most 20,000 bytes.
        files = sections("agent-delivery")
        self.assertIn(11, files)
        self.assertRegex(files[11].read_text(encoding="utf-8").splitlines()[0],
                         r"^## 11\. Merging Ticket PRs and the Sprint Tip$")
        for number in (7, 11):
            with self.subTest(section=number):
                self.assertLessEqual(len(files[number].read_bytes()), PARALLEL_FLOW_MAX_BYTES)

    def test_the_rules_table_and_its_sessions_part_stay_under_their_budget(self):
        # #1781 AC1: Section 10 is split along its tables into the rules table and Section 13,
        # its Sessions part, each at most 18,000 bytes.
        files = sections("agent-delivery")
        self.assertIn(13, files)
        lines = files[13].read_text(encoding="utf-8").splitlines()
        self.assertRegex(lines[0], r"^## 13\. Session Rules and Their Enforcers$")
        self.assertIn("### Sessions", lines)
        self.assertNotIn("### Sessions", files[10].read_text(encoding="utf-8").splitlines())
        for number in (10, 13):
            with self.subTest(section=number):
                self.assertLessEqual(len(files[number].read_bytes()), RULES_TABLE_MAX_BYTES)

    def test_the_preflight_section_keeps_its_rules_and_the_release_rules_move(self):
        # #1737 AC2: Section 3 keeps what the delivery preflight needs, at most 14,000 bytes;
        # the release, hotfix and board rules are in Section 7, and nothing is held any more.
        files = sections("agile-workflow")
        self.assertIn(7, files)
        self.assertRegex(files[7].read_text(encoding="utf-8").splitlines()[0],
                         r"^## 7\. Releases and the Board$")
        self.assertLessEqual(len(files[3].read_bytes()), PREFLIGHT_SECTION_MAX_BYTES)
        text = files[3].read_text(encoding="utf-8")
        kept, moved = section_titles(files[3]), section_titles(files[7])
        for words in PREFLIGHT_KEPT:
            with self.subTest(kept=words):
                self.assertIn(words, text)
        for title in RELEASE_MOVED:
            with self.subTest(moved=title):
                self.assertIn(title, moved)
                self.assertNotIn(title, kept)
        self.assertEqual(SPLIT_MARGIN_HELD, {})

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
        # #1854: the sprint-close sections are the Integrator's and the Lead's, not the
        # Implementer's.
        self.assertNotRegex(text, r"agent-delivery/references/1[45]-")

    def test_the_integrator_names_the_acceptance_review_and_changelog_files(self):
        text = step_one("integrator")
        # #1854: Section 14 holds the sprint tip, changelog, acceptance review and retrospective.
        self.assert_names(text, "agent-delivery", (2, 5, 7, 14))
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
