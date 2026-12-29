"""Each known repeat of the always-loaded files has one home (#1855 AC4).

`AGENTS.md`, the runtime adapters (`CLAUDE.md`, `GEMINI.md`, `.grok/rules/grok-adapter.md`), the
Lead's file `.claude/commands/lead.md` and the role definitions under `.claude/agents/` load
before a role acts, or, for the Lead's file, before the Lead starts a role. A rule copied into
two of them costs every role its bytes twice and drifts. `scripts/rule_repeats.py` only matches
identical sentences of 20 words, so a reworded repeat passes it; this module pins the known ones
by a marker, a phrase only the rule's statement holds:

  - the full signal-command list and the `MAINTAINER-VERDICT` deprecation: `AGENTS.md` only;
  - the conditions of `reviewer_local_gates`: no file here (their home is `agent-delivery`
    Section 3, step 1), and each definition that names the switch points there;
  - the `--timeout 170` test commands: at most once per definition, in no other file;
  - the detached-checkout explanation: once, in `.claude/agents/implementer.md`.

A file a project does not hold is not judged: its runtime is not installed. A project may edit
these files, so the repository check runs in the template repository only.

Run: python3 -m unittest discover -s .agents/policy/tests -p 'test_one_home_markers.py'
"""
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]

DEFINITIONS = (".claude/agents/implementer.md", ".claude/agents/integrator.md",
               ".claude/agents/reviewer.md")
FILES = ("AGENTS.md", "CLAUDE.md", "GEMINI.md", ".grok/rules/grok-adapter.md",
         ".claude/commands/lead.md") + DEFINITIONS
LOCAL_GATES_POINTER = "`agent-delivery` Section 3, step 1"
# (marker, the files that may hold it, how many times each may hold it).
MARKERS = (
    ("`killall5`", ("AGENTS.md",), 1),
    ("MAINTAINER-VERDICT", ("AGENTS.md",), 1),
    ("step summary", (), 0),
    ("nor any file under `.github/`", (), 0),
    # The quiet form the definitions run since #1857; a marker without its closing backtick
    # also catches a repeat of the form without `--quiet`.
    ("`python3 scripts/run_tests.py -s .agents/policy/tests --timeout 170", DEFINITIONS, 1),
    ("`python3 scripts/run_tests.py -s tests --timeout 170", DEFINITIONS, 1),
    ("git switch --detach origin/<branch>", (".claude/agents/implementer.md",), 1),
)


def in_template(root):
    """Whether `root` is the template repository: it holds its CI and README (#949)."""
    return ((root / ".github" / "workflows" / "template-ci.yml").exists()
            and (root / "README.md").exists())


def read(root, files=FILES):
    """{file: text} for each of `files` that `root` holds."""
    return {name: (root / name).read_text(encoding="utf-8")
            for name in files if (root / name).is_file()}


def repeats(texts, markers=MARKERS):
    """One line per marker that a file outside its home holds, or its home holds too often,
    and per definition that names `reviewer_local_gates` without the pointer to its home."""
    problems = []
    for marker, homes, most in markers:
        for name, text in sorted(texts.items()):
            count = text.count(marker)
            allowed = most if name in homes else 0
            if count > allowed:
                problems.append(f"{name} holds {marker!r} {count} times, at most {allowed}: "
                                f"state it at its home and point there")
    for name in DEFINITIONS:
        text = texts.get(name, "")
        if "reviewer_local_gates" in text and LOCAL_GATES_POINTER not in text:
            problems.append(f"{name} names `reviewer_local_gates` without "
                            f"{LOCAL_GATES_POINTER}")
    return problems


class RepeatsTest(unittest.TestCase):
    def test_a_marker_at_its_home_passes(self):
        texts = {"AGENTS.md": "the list ends `killall5`.",
                 ".claude/agents/implementer.md": "`git switch --detach origin/<branch>`"}
        self.assertEqual(repeats(texts), [])

    def test_a_marker_back_in_a_second_file_is_named(self):
        texts = {"AGENTS.md": "`kill`, `killall5`", "CLAUDE.md": "`skill`, `killall5`"}
        [problem] = repeats(texts)
        self.assertIn("CLAUDE.md holds '`killall5`' 1 times, at most 0", problem)

    def test_a_marker_twice_at_its_home_is_named(self):
        command = "`python3 scripts/run_tests.py -s tests --timeout 170`"
        texts = {".claude/agents/integrator.md": f"{command} and again {command}"}
        [problem] = repeats(texts)
        self.assertIn(".claude/agents/integrator.md", problem)
        self.assertIn("2 times, at most 1", problem)

    def test_a_marker_with_no_home_is_named_anywhere(self):
        [problem] = repeats({".claude/agents/reviewer.md": "confirm it in the step summary"})
        self.assertIn("'step summary' 1 times, at most 0", problem)

    def test_a_definition_naming_the_switch_points_to_its_home(self):
        [problem] = repeats({".claude/agents/integrator.md": "read `reviewer_local_gates`"})
        self.assertIn(LOCAL_GATES_POINTER, problem)
        self.assertEqual(repeats({".claude/agents/integrator.md":
                                  f"read `reviewer_local_gates` ({LOCAL_GATES_POINTER})"}), [])

    def test_a_file_the_project_does_not_hold_is_not_judged(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "AGENTS.md").write_text("`killall5`", encoding="utf-8")
            self.assertEqual(read(root), {"AGENTS.md": "`killall5`"})


class RepositoryTest(unittest.TestCase):
    @unittest.skipUnless(in_template(REPO_ROOT), "not the template repository")
    def test_each_known_repeat_has_one_home(self):
        self.assertEqual(repeats(read(REPO_ROOT)), [])


if __name__ == "__main__":
    unittest.main()
