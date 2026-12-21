"""The `requires:` check of a skill's frontmatter (#714), shipped with `.agents/policy`.

Not a test module (no `test_` prefix): `test_skill_requires.py` runs it, and the template's
`tests/test_routing_table.py` imports `skill_refs` and `section_exists` from it, so both read
skill citations the same way. The rule itself is stated in `AGENTS.md` Section 2.

A skill's optional `requires:` key lists the skills and sections it builds on, as `<skill>` or
`<skill>/<section>` entries, unquoted or quoted, in a flow (`[a, b/1]`) or block (`- a`) list.
An empty list states no requirement. A skill with entries opens its body with the line rendered
from them (`Load first: agent-delivery Section 1`), and every "`<skill>` Section N" a skill
that is not a template skill cites in its files must be covered by an entry; a bare `<skill>`
entry covers every section of that skill.

The template skills come from a fixed source, never from the directory listing, so a project
skill placed beside them is still checked: in an installed project, the `SKILL.md` paths that
`.agents/template-manifest.json` records (written by `scripts/install.sh`); in the template
repository, the skills git tracks (`git ls-files`, the list the installer copies), so a
gitignored local skill is checked too.
"""
import json
import re
import subprocess
from pathlib import Path

from skill_text import SKILLS

REPO_ROOT = SKILLS.parents[1]
MANIFEST = Path(".agents") / "template-manifest.json"
SKILL_PATH = re.compile(r"\.agents/skills/([^/]+)/SKILL\.md")
SKILL_REF = re.compile(
    r"`(?P<skill>[a-z][a-z0-9]*(?:-[a-z0-9]+)*)`"
    r"(?: Sections? (?P<nums>\d+(?:(?:,? and |, )\d+)*))?")
ENTRY = re.compile(r"^(?P<skill>[a-z][a-z0-9]*(?:-[a-z0-9]+)*)(?:/(?P<number>\d+))?$")
LOAD_FIRST = "Load first:"


def skill_refs(text):
    """[(skill, [section numbers])] named as "`<skill>`" or "`<skill>` Section(s) N", in order."""
    refs = []
    for match in SKILL_REF.finditer(text):
        nums = [int(n) for n in re.findall(r"\d+", match.group("nums") or "")]
        refs.append((match.group("skill"), nums))
    return refs


def section_exists(skills, skill, number):
    """Whether the skill has Section `number`: a reference file, or a heading in `SKILL.md`."""
    references = skills / skill / "references"
    if references.is_dir():
        return any(references.glob(f"{number}-*.md"))
    text = (skills / skill / "SKILL.md").read_text(encoding="utf-8")
    return re.search(rf"^#{{2,3}} {number}\. \S", text, re.MULTILINE) is not None


def template_skills(root=REPO_ROOT):
    """The names of the template's own skills under `root` (see the module docstring)."""
    manifest = root / MANIFEST
    if manifest.is_file():
        paths = json.loads(manifest.read_text(encoding="utf-8"))["files"]
    elif (root / "components" / "project-sync").is_dir():
        listed = subprocess.run(["git", "-C", str(root), "ls-files", "--", ".agents/skills"],
                                check=True, capture_output=True, text=True)
        paths = listed.stdout.splitlines()
    else:
        raise FileNotFoundError(f"{manifest} is missing: run scripts/install.sh to write it")
    return frozenset(match.group(1) for match in map(SKILL_PATH.fullmatch, paths) if match)


def split_frontmatter(text):
    """(frontmatter, body) of a `SKILL.md`; empty frontmatter when it has none."""
    match = re.match(r"---\n(.*?)\n---\n", text, re.DOTALL)
    if not match:
        return "", text
    return match.group(1), text[match.end():]


def unquote(item):
    item = item.strip()
    if len(item) >= 2 and item[0] == item[-1] and item[0] in "\"'":
        return item[1:-1].strip()
    return item


def requires(frontmatter):
    """The `requires:` entries, unquoted, from a flow or block list; None without the key."""
    lines = frontmatter.splitlines()
    for index, line in enumerate(lines):
        match = re.match(r"^requires:\s*(.*)$", line)
        if not match:
            continue
        value = match.group(1).strip()
        if value:
            items = value[1:-1] if value.startswith("[") and value.endswith("]") else value
            return [unquote(item) for item in items.split(",") if unquote(item)]
        entries = []
        for item in lines[index + 1:]:
            block = re.match(r"^\s+-\s+(.+?)\s*$", item)
            if not block:
                break
            entries.append(unquote(block.group(1)))
        return entries
    return None


def load_first_line(entries):
    """The line a skill with these `requires:` entries opens its body with."""
    names = []
    for entry in entries:
        match = ENTRY.match(entry)
        number = match.group("number") if match else None
        names.append(f"{match.group('skill')} Section {number}" if number else entry)
    return f"{LOAD_FIRST} {', '.join(names)}"


def first_line(body):
    return next((line.strip() for line in body.splitlines() if line.strip()), "")


def skill_text(skills, name):
    """The skill's `SKILL.md` and its reference files, without its `Load first:` line."""
    paths = [skills / name / "SKILL.md"] + sorted((skills / name).glob("references/*.md"))
    text = "\n".join(path.read_text(encoding="utf-8") for path in paths)
    return "\n".join(line for line in text.splitlines() if not line.startswith(LOAD_FIRST))


def citations(skills, name):
    """[(skill, section)] the skill cites as "`<skill>` Section N" of another existing skill."""
    found = []
    for skill, numbers in skill_refs(skill_text(skills, name)):
        if skill != name and (skills / skill / "SKILL.md").is_file():
            found += [(skill, number) for number in numbers if (skill, number) not in found]
    return found


def requires_problems(skills, template):
    """Each disagreement of a skill's `requires:` with its `Load first:` line and citations;
    `template` names the skills exempt from the citation rule."""
    problems = []
    for path in sorted(skills.glob("*/SKILL.md")):
        name = path.parent.name
        frontmatter, body = split_frontmatter(path.read_text(encoding="utf-8"))
        entries = requires(frontmatter) or []
        opening = first_line(body)
        if not entries:
            if opening.startswith(LOAD_FIRST):
                problems.append(f"{name}: '{opening}' without requires: entries")
        else:
            expected = load_first_line(entries)
            if opening != expected:
                problems.append(f"{name}: body must open with '{expected}', found '{opening}'")
        whole, sections = set(), set()
        for entry in entries:
            match = ENTRY.match(entry)
            if not match:
                problems.append(f"{name}: requires {entry}: not <skill> or <skill>/<section>")
                continue
            skill, number = match.group("skill"), match.group("number")
            if not (skills / skill / "SKILL.md").is_file():
                problems.append(f"{name}: requires {entry}: no skill {skill}")
            elif number is None:
                whole.add(skill)
            elif not section_exists(skills, skill, int(number)):
                problems.append(f"{name}: requires {entry}: no {skill} Section {number}")
            else:
                sections.add((skill, int(number)))
        if name in template:
            continue
        problems += [f"{name}: cites {skill} Section {number} without requires: {skill}/{number}"
                     for skill, number in citations(skills, name)
                     if skill not in whole and (skill, number) not in sections]
    return problems
