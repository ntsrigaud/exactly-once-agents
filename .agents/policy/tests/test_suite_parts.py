"""The policy suite runs as one foreground command through the runner, well under the limit.

A shell call of an agent runtime moves a command that runs longer than about 180 s to the
background, whatever timeout it asks for, and an agent then hands back while its gate still
runs (#444, template ADR 0040). `python3 -m unittest discover -s .agents/policy/tests` runs
about 4,050 tests in about 460 s, so agents ran it as eight hand-split parts. Since #1614 the
local gate is one command, `python3 scripts/run_tests.py -s .agents/policy/tests --timeout
170`, which runs each module in its own process and needs no edit when a module is added.

Since #1641 the Reviewer runs the runner too. The parts below stay as its fallback on a head
without the runner: `agent-delivery` Section 7 lists them, and together they run every module
exactly once. `tests/test_gate_parts.py` does the same for the template's `tests/`.

Run: python3 -m unittest discover -s .agents/policy/tests -p 'test_s*.py'
"""
import fnmatch
import re
import unittest
from pathlib import Path

TESTS = Path(__file__).resolve().parent
ROOT = TESTS.parents[2]
README = ROOT / "README.md"
TEMPLATE_CI = ROOT / ".github/workflows/template-ci.yml"
SKILL = ROOT / ".agents/skills/agent-delivery/references"
SECTION_7 = SKILL / "7-running-tickets-in-parallel.md"
SECTION_9 = SKILL / "9-session-lifecycle.md"

# The local gate of the policy suite: one runner command, every module in its own process.
RUNNER = "python3 scripts/run_tests.py -s .agents/policy/tests"
# The shell's foreground limit, about 180 s: the runner's `--timeout` stays under it, so a
# stuck module is killed in the foreground instead of moving the call to the background.
FOREGROUND_LIMIT = 180
# The Reviewer's fallback parts on a head without the runner (since #1641 it runs the runner):
# each module pattern, as `python3 -m unittest discover -s .agents/policy/tests -p '<pattern>'`
# runs it. Together they run every module once, and every `test_<lowercase letter>` name has a
# part, so a new module needs no edit here.
PARTS = (
    "test_a[!g]*.py",
    "test_ag*.py",
    "test_[b-o]*.py",
    "test_p[!o]*.py",
    "test_po*.py",
    "test_[q-r]*.py",
    "test_s*.py",
    "test_[t-z]*.py",
)
# The pattern `discover` uses without -p: every module it would run.
DISCOVERED = "test*.py"


def parts_of(module, parts=PARTS):
    return [pattern for pattern in parts if fnmatch.fnmatchcase(module, pattern)]


def runner_timeouts(text, command=RUNNER):
    """The `--timeout` of each mention of `command` in a code span of `text`, with or without
    the runner's `--quiet` (#1857)."""
    return [int(value) for value in
            re.findall(rf"`{re.escape(command)} --timeout (\d+)(?: --quiet)?`", text)]


def reviewer_parts(text, directory):
    """The patterns Section 7 lists for the Reviewer's parts of `directory`."""
    match = re.search(rf"for `{re.escape(directory)}`, each of ((?:`[^`]+`(?:,? and |, )?)+)",
                      text)
    return tuple(re.findall(r"`([^`]+)`", match.group(1))) if match else ()


class RunnerGateTest(unittest.TestCase):
    def test_section_7_names_the_runner_with_a_timeout_under_the_limit(self):
        timeouts = runner_timeouts(SECTION_7.read_text())
        self.assertTrue(timeouts, f"Section 7 names no `{RUNNER} --timeout <s>`")
        for value in timeouts:
            with self.subTest(timeout=value):
                self.assertLess(value, FOREGROUND_LIMIT)

    def test_section_9_names_the_runner_command(self):
        self.assertIn(f"`{RUNNER}", SECTION_9.read_text())

    def test_section_7_no_longer_runs_the_suite_as_unittest_parts_for_every_role(self):
        # The parts are the Reviewer's fallback only, named by pattern, and Section 7 says the
        # Reviewer runs the runner since #1641; the old eight full commands are gone.
        section = SECTION_7.read_text()
        self.assertNotIn("python3 -m unittest discover -s .agents/policy/tests -p", section)
        self.assertIn("#1641", section)

    @unittest.skipUnless(TEMPLATE_CI.exists() and README.exists(), "not the template repository")
    def test_the_readme_lists_the_runner_command_with_its_wall_time(self):
        rows = re.findall(rf"^\| `{re.escape(RUNNER)} --timeout (\d+)` \| about \d+ s \|",
                          README.read_text(), re.MULTILINE)
        self.assertEqual(len(rows), 1, f"README.md lists `{RUNNER}` in no table row or in two")
        self.assertLess(int(rows[0]), FOREGROUND_LIMIT)

    @unittest.skipUnless(TEMPLATE_CI.exists() and README.exists(), "not the template repository")
    def test_the_readme_drops_the_parts_and_their_durations(self):
        readme = README.read_text()
        self.assertNotIn("| `python3 -m unittest discover -s .agents/policy/tests -p", readme)
        self.assertNotIn("discover -s .agents/policy/tests` (about", readme)


class ReviewerPartsTest(unittest.TestCase):
    def modules(self):
        return sorted(p.name for p in TESTS.glob(DISCOVERED) if p.is_file())

    def test_section_7_lists_the_reviewer_parts(self):
        self.assertEqual(reviewer_parts(SECTION_7.read_text(), ".agents/policy/tests"), PARTS)

    def test_every_module_is_in_exactly_one_part(self):
        modules = self.modules()
        self.assertIn("test_suite_parts.py", modules)
        for module in modules:
            with self.subTest(module=module):
                self.assertEqual(len(parts_of(module)), 1,
                                 f"{module} matches {parts_of(module) or 'no part'}; "
                                 f"name it so that exactly one of {PARTS} matches it")

    def test_the_check_catches_a_module_in_no_part_or_in_two(self):
        self.assertEqual(parts_of("test_Policy.py"), [])
        self.assertEqual(parts_of("test_1st.py"), [])
        self.assertEqual(parts_of("testpolicy.py"), [])
        self.assertEqual(parts_of("test_policy.py", PARTS + ("test_p*.py",)),
                         ["test_po*.py", "test_p*.py"])

    def test_a_module_of_any_lowercase_name_has_a_part(self):
        for letter in "abcdefghijklmnopqrstuvwxyz":
            for name in (f"test_{letter}x.py", f"test_{letter}g_x.py", f"test_{letter}o_x.py",
                         f"test_{letter}_x.py"):
                with self.subTest(module=name):
                    self.assertEqual(len(parts_of(name)), 1, name)

    def test_every_part_runs_a_module(self):
        modules = self.modules()
        for pattern in PARTS:
            with self.subTest(part=pattern):
                self.assertTrue(fnmatch.filter(modules, pattern), f"{pattern} runs nothing")


if __name__ == "__main__":
    unittest.main()
