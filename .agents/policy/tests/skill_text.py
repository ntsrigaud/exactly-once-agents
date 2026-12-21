"""The whole text of a skill, for tests that check what a skill states (#583).

Not a test module (no `test_` prefix): discovery imports it only through the tests using it.

A large skill is a short `SKILL.md` index plus one file per section under `references/`, named
`<N>-<slug>.md` with its section heading kept, so "`agent-delivery` Section N" still resolves.
`skill_text` returns the index followed by each reference file in section order: a test that
looks for a rule, or parses a numbered section, reads the skill as one text wherever the rule
lives. A skill without `references/` is its `SKILL.md`.
"""
from pathlib import Path

SKILLS = Path(__file__).resolve().parents[2] / "skills"


def reference_files(name, skills=SKILLS):
    """The reference files of a skill, in section order (`section_key`)."""
    directory = skills / name / "references"
    if not directory.is_dir():
        return []
    return sorted(directory.glob("*.md"), key=section_key)


def section_key(path):
    """Numbered files first, by number, then the others by name."""
    number = path.name.split("-", 1)[0]
    return (0, int(number), path.name) if number.isdigit() else (1, 0, path.name)


def skill_text(name, skills=SKILLS):
    """The skill's `SKILL.md` followed by its reference files, one newline between files."""
    parts = [(skills / name / "SKILL.md").read_text(encoding="utf-8")]
    parts += [path.read_text(encoding="utf-8") for path in reference_files(name, skills)]
    return "\n".join(parts)
