"""The policy suite runs as named parts, each a foreground gate well under the shell's limit.

A shell call of an agent runtime moves a command that runs longer than about 180 s to the
background, whatever timeout it asks for, and an agent then hands back while its gate still
runs (#444, template ADR 0040). `python3 -m unittest discover -s .agents/policy/tests` runs
about 3,470 tests in about 460 s (#947, #1354), so agents run it as the parts below, each its
own command, which together run every test module of the suite exactly once. The parts are
plain `-p` patterns, so a workflow can loop over them, and a new module joins the part its
name matches. `tests/test_gate_parts.py` does the same for the template's `tests/`.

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
SECTION_7 = ROOT / ".agents/skills/agent-delivery/references/7-running-tickets-in-parallel.md"

# Each part's module pattern, as `python3 -m unittest discover -s .agents/policy/tests -p
# '<pattern>'` runs it. `test_policy.py` alone takes about 64 s, the `test_po*` part. Each
# part stays under LIMIT on the maintainer's host (#1354): split a part that nears it, and
# update `README.md` and agent-delivery Section 7.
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
# The most a part may take, in the seconds README.md states for it: well under the shell's
# limit of about 180 s, so a slower host still finishes a part in the foreground (#1354).
LIMIT = 150
# The pattern `discover` uses without -p: every module it would run.
DISCOVERED = "test*.py"


def command(pattern):
    return f"python3 -m unittest discover -s .agents/policy/tests -p '{pattern}'"


def parts_of(module, parts=PARTS):
    return [pattern for pattern in parts if fnmatch.fnmatchcase(module, pattern)]


class SuitePartsTest(unittest.TestCase):
    def modules(self):
        return sorted(p.name for p in TESTS.glob(DISCOVERED) if p.is_file())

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
        # A new module needs no edit here: every `test_<lowercase letter><more>` name is in a
        # part (#1354), whatever its second letter.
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

    def test_a_module_that_names_a_part_names_its_own(self):
        pattern_line = (r"^Run: (python3 -m unittest discover -s \.agents/policy/tests "
                        r"-p '(?:" + "|".join(re.escape(p) for p in PARTS) + r")')$")
        for module in self.modules():
            with self.subTest(module=module):
                named = re.findall(pattern_line, (TESTS / module).read_text(), re.MULTILINE)
                self.assertIn(named, ([], [command(pattern) for pattern in parts_of(module)]))

    @unittest.skipUnless(TEMPLATE_CI.exists() and README.exists(), "not the template repository")
    def test_the_readme_lists_each_part_with_its_duration(self):
        readme = README.read_text()
        listed = re.findall(r"^\| `(python3 -m unittest discover -s \.agents/policy/tests "
                            r"-p '[^']+')` \| about \d+ s \|", readme, re.MULTILINE)
        self.assertEqual(listed, [command(pattern) for pattern in PARTS])

    @unittest.skipUnless(TEMPLATE_CI.exists() and README.exists(), "not the template repository")
    def test_each_part_the_readme_lists_takes_under_the_limit(self):
        seconds = re.findall(r"^\| `python3 -m unittest discover -s \.agents/policy/tests "
                             r"-p '[^']+'` \| about (\d+) s \|", README.read_text(), re.MULTILINE)
        self.assertTrue(seconds)
        for value in seconds:
            with self.subTest(seconds=value):
                self.assertLess(int(value), LIMIT)

    @unittest.skipUnless(TEMPLATE_CI.exists() and README.exists(), "not the template repository")
    def test_the_policy_part_time_here_is_the_readme_one(self):
        # The time this module states for the `test_po*` part is the one README.md lists for
        # it, so the two never drift apart (#1475).
        stated = re.findall(r"`test_policy\.py` alone takes about (\d+) s", Path(__file__)
                            .read_text())
        listed = re.findall(r"^\| `python3 -m unittest discover -s \.agents/policy/tests "
                            r"-p 'test_po\*\.py'` \| about (\d+) s \|", README.read_text(),
                            re.MULTILINE)
        self.assertEqual(len(stated), 1)
        self.assertEqual(stated, listed)

    @unittest.skipUnless(TEMPLATE_CI.exists() and README.exists(), "not the template repository")
    def test_the_readme_drops_the_single_run_figure(self):
        readme = README.read_text()
        self.assertNotIn("discover -s .agents/policy/tests` (about", readme)

    def test_agent_delivery_section_7_lists_each_part(self):
        section = SECTION_7.read_text()
        listed = re.findall(r"`(python3 -m unittest discover -s \.agents/policy/tests "
                            r"-p '[^']+')`", section)
        self.assertEqual(listed, [command(pattern) for pattern in PARTS])


if __name__ == "__main__":
    unittest.main()
