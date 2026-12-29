"""Runs of docker/entrypoint.sh's roles: `it` (ticket 1.4, AC4), `check` and `unit` (ticket 2.4),
and the `unit` role's coverage and expected suites (ticket 2b.1, AC3 and AC4).

`make it` under Compose and the GB10 CI step `allinone it` run the `it` role; `make check` and
`make unit` inside eoa-app, and the native CI jobs on the runner itself, run `check` and `unit`.
The script is copied into a temporary `app/docker/`, as in the image's /app, so the test
directories beside it can be present or missing. A stub `python` logs each call and runs
nothing, except in `RealPytest`, where `python` is the interpreter running these tests.
"""

import importlib.util
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ENTRYPOINT = ROOT / "docker" / "entrypoint.sh"
PYPROJECT = ROOT / "pyproject.toml"

STUB = """#!/bin/sh
printf '%s\\n' "$*" >> "$STUB_LOG"
exit 0
"""

# The stub of the native roles: logs its working directory and arguments, and fails the calls
# whose arguments contain STUB_FAIL.
NATIVE_STUB = """#!/bin/sh
printf '%s|%s\\n' "$PWD" "$*" >> "$STUB_LOG"
if [ -n "${STUB_FAIL:-}" ]; then
  case "$*" in
    *"$STUB_FAIL"*) echo "stub python: $* fails" >&2; exit 1 ;;
  esac
fi
exit 0
"""

DSN = "postgresql://postgres@postgres:5432/postgres"

ADR_0010 = ROOT / "docs" / "adr" / "0010-where-the-gates-run.md"

# The trees ruff checks: the Python under docker/ too, since ticket 4a.4 (#87, AC1).
LINTED = "src tests docker"
RUFF = f"-m ruff check --no-cache {LINTED}"
# The format check of the lint gate (ticket 2b.1, AC1): fails on a file ruff would reformat.
FORMAT = f"-m ruff format --check --no-cache {LINTED}"
MYPY = "-m mypy --cache-dir=/dev/null"
# What mypy checks (pyproject.toml's `files`): eoa and the launcher helpers, never the tests
# (ticket 4a.4, #87, AC2; ADR 0010's amendment gives the reason).
TYPED = ["src/eoa", "docker/hello.py", "docker/versions.py"]

# The unit role's coverage (ticket 2b.1, AC3): each suite's run adds to one data file, measured
# as pyproject.toml's [tool.coverage.run] says; the report after the runs applies fail_under.
COV = "--cov --cov-append --cov-report= --cov-fail-under=0"
REPORT = "-m coverage report"

# The one line of the unit role that declares the suites not yet present (#68).
DECLARATION = re.compile(r'^    not_yet_present="[^"]*"$', re.M)


class AppTree(unittest.TestCase):
    """A temporary /app holding a copy of the entrypoint and a bin directory for `python`."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.bin_dir = self.root / "bin"
        self.bin_dir.mkdir()
        self.app = self.root / "app"
        (self.app / "docker").mkdir(parents=True)
        self.entrypoint = self.app / "docker" / "entrypoint.sh"
        shutil.copy2(ENTRYPOINT, self.entrypoint)
        self.log = self.root / "python.log"
        self.env = dict(
            os.environ,
            PATH=f"{self.bin_dir}{os.pathsep}{os.environ['PATH']}",
            STUB_LOG=str(self.log),
        )

    def declare_not_yet_present(self, suites):
        """Rewrites the copy's one declaration line, as a later ticket would edit the script."""
        text = self.entrypoint.read_text(encoding="utf-8")
        text, count = DECLARATION.subn(f'    not_yet_present="{suites}"', text)
        self.assertEqual(count, 1, "the unit role declares not_yet_present on one line")
        self.entrypoint.write_text(text, encoding="utf-8")

    def stub_python(self, text):
        python = self.bin_dir / "python"
        python.write_text(text, encoding="utf-8")
        python.chmod(python.stat().st_mode | stat.S_IXUSR)

    def run_role(self, *args, **env):
        result = subprocess.run(
            ["bash", str(self.entrypoint), *args],
            capture_output=True,
            text=True,
            env=dict(self.env, **env),
            check=False,
            cwd=self.root,
        )
        calls = self.log.read_text(encoding="utf-8").splitlines() if self.log.exists() else []
        return result, calls


class CheckRole(AppTree):
    def setUp(self):
        super().setUp()
        self.stub_python(NATIVE_STUB)

    def expected(self):
        return [f"{self.app}|{RUFF}", f"{self.app}|{FORMAT}", f"{self.app}|{MYPY}"]

    def test_check_runs_ruff_its_format_check_then_mypy_from_the_app_directory(self):
        result, calls = self.run_role("check")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls, self.expected())

    def test_check_fails_when_ruff_fails_and_still_runs_mypy(self):
        result, calls = self.run_role("check", STUB_FAIL="ruff check")
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertEqual(calls, self.expected())

    def test_check_fails_when_the_format_check_fails_and_still_runs_mypy(self):
        result, calls = self.run_role("check", STUB_FAIL="ruff format")
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertEqual(calls, self.expected())

    def test_check_fails_when_mypy_fails(self):
        result, calls = self.run_role("check", STUB_FAIL="mypy")
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertEqual(calls, self.expected())

    def test_the_header_says_check_covers_the_python_under_docker(self):
        header = ENTRYPOINT.read_text(encoding="utf-8").split("set -euo pipefail")[0]
        role = header.split("#   check ")[1].split("#   unit ")[0]
        role = re.sub(r"\s*\n#\s*", " ", role)
        self.assertIn("ruff on src, tests and docker", role)
        self.assertIn("mypy on src/eoa, docker/hello.py and docker/versions.py", role)


@unittest.skipIf(
    importlib.util.find_spec("ruff") is None,
    "ruff is absent from this interpreter: the native CI jobs run these",
)
class RealRuff(AppTree):
    """The `check` role with the real ruff, under the project's pyproject.toml: a file that
    passes `ruff check` but that ruff would reformat fails the role (ticket 2b.1, AC1). mypy is
    stubbed: CheckConfiguration and the native jobs cover it."""

    FORMATTED = 'VALUE = {"a": 1}\n'
    UNFORMATTED = "VALUE = {'a': 1}\n"

    def setUp(self):
        super().setUp()
        self.stub_python(
            '#!/bin/sh\ncase "$*" in\n  "-m mypy"*) exit 0 ;;\nesac\n'
            f'exec "{sys.executable}" "$@"\n'
        )
        shutil.copy2(PYPROJECT, self.app / "pyproject.toml")
        self.write("src/eoa/__init__.py", self.FORMATTED)

    def write(self, relative, text):
        path = self.app / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def test_a_formatted_tree_passes(self):
        self.write("tests/unit/test_value.py", self.FORMATTED)
        result, _ = self.run_role("check")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_an_unformatted_test_file_fails_naming_it(self):
        self.write("tests/unit/test_value.py", self.UNFORMATTED)
        result, _ = self.run_role("check")
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("All checks passed", result.stdout)
        self.assertIn("tests/unit/test_value.py", result.stdout + result.stderr)

    def test_an_unformatted_file_under_docker_fails_naming_it(self):
        # Ticket 4a.4 (#87), AC1: the Python under docker/ is checked as src and tests are.
        self.write("tests/unit/test_value.py", self.FORMATTED)
        self.write("docker/tests/test_value.py", self.UNFORMATTED)
        result, _ = self.run_role("check")
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("All checks passed", result.stdout)
        self.assertIn("docker/tests/test_value.py", result.stdout + result.stderr)

    def test_a_lint_finding_under_docker_fails_naming_it(self):
        self.write("tests/unit/test_value.py", self.FORMATTED)
        self.write("docker/helper.py", "import os\n")
        result, _ = self.run_role("check")
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("F401", result.stdout)
        self.assertIn("docker/helper.py", result.stdout)


class UnitRole(AppTree):
    def setUp(self):
        super().setUp()
        self.stub_python(NATIVE_STUB)

    def suite(self, name):
        (self.app / "tests" / name).mkdir(parents=True)

    def test_unit_runs_both_suites_then_the_coverage_report_as_the_role_is_committed(self):
        # Ticket 4.1 (#13), AC6: tests/property holds a test, so the role declares no suite
        # not yet present and runs both, with no line about a declaration.
        self.suite("unit")
        self.suite("property")
        result, calls = self.run_role("unit")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            calls,
            [
                f"{self.app}|-m pytest tests/unit {COV}",
                f"{self.app}|-m pytest tests/property {COV}",
                f"{self.app}|{REPORT}",
            ],
        )
        self.assertNotIn("not yet present", result.stderr)

    def test_unit_fails_naming_the_property_suite_when_it_is_missing_as_committed(self):
        # Nothing excuses tests/property any more: without it the role fails, naming it.
        self.suite("unit")
        result, calls = self.run_role("unit")
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("tests/property is missing", result.stderr)
        self.assertEqual(calls, [f"{self.app}|-m pytest tests/unit {COV}", f"{self.app}|{REPORT}"])

    def test_unit_runs_tests_unit_then_the_coverage_report_while_property_is_declared(self):
        # The declaration still excuses a suite a later ticket adds: no run, a line naming it,
        # a pass.
        self.declare_not_yet_present("tests/property")
        self.suite("unit")
        result, calls = self.run_role("unit")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls, [f"{self.app}|-m pytest tests/unit {COV}", f"{self.app}|{REPORT}"])
        self.assertIn("tests/property", result.stderr)
        self.assertIn("not yet present", result.stderr)

    def test_unit_runs_pytest_once_per_suite_and_forwards_its_arguments(self):
        # One run per directory: pytest exits 5 when a run collects no test, so an existing
        # suite that collects nothing fails, even beside a suite that has tests.
        self.declare_not_yet_present("")
        self.suite("unit")
        self.suite("property")
        result, calls = self.run_role("unit", "-x", "-q")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            calls,
            [
                f"{self.app}|-m pytest tests/unit {COV} -x -q",
                f"{self.app}|-m pytest tests/property {COV} -x -q",
                f"{self.app}|{REPORT}",
            ],
        )

    def test_unit_fails_when_a_suite_fails_and_still_runs_the_other_and_the_report(self):
        self.declare_not_yet_present("")
        self.suite("unit")
        self.suite("property")
        result, calls = self.run_role("unit", STUB_FAIL="tests/unit")
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertEqual(len(calls), 3, calls)
        self.assertEqual(calls[-1], f"{self.app}|{REPORT}")

    def test_unit_fails_when_the_property_suite_fails(self):
        self.declare_not_yet_present("")
        self.suite("unit")
        self.suite("property")
        result, _ = self.run_role("unit", STUB_FAIL="tests/property")
        self.assertNotEqual(result.returncode, 0, result.stdout)

    def test_unit_fails_when_the_coverage_report_fails(self):
        # The report applies fail_under: coverage under the threshold fails the role (AC3).
        self.suite("unit")
        self.suite("property")
        result, calls = self.run_role("unit", STUB_FAIL="coverage report")
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertEqual(calls[-1], f"{self.app}|{REPORT}")

    def test_unit_fails_naming_a_missing_suite_that_is_not_declared(self):
        # #68, ticket 2b.1 AC4: a deleted or renamed suite no longer passes in silence.
        self.declare_not_yet_present("")
        self.suite("unit")
        result, calls = self.run_role("unit")
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("tests/property", result.stderr)
        self.assertIn("missing", result.stderr)
        self.assertIn(f"{self.app}|-m pytest tests/unit {COV}", calls)

    def test_unit_fails_naming_tests_unit_when_it_is_missing(self):
        result, calls = self.run_role("unit")
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("tests/unit", result.stderr)
        self.assertEqual(calls, [])

    def test_unit_fails_while_a_suite_declared_not_yet_present_exists(self):
        # The declaration cannot outlive the suite: once tests/property exists, it is run and
        # the role fails until its declaration is removed.
        self.declare_not_yet_present("tests/property")
        self.suite("unit")
        self.suite("property")
        result, calls = self.run_role("unit")
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("not_yet_present", result.stderr)
        self.assertIn(f"{self.app}|-m pytest tests/property {COV}", calls)

    def test_unit_keeps_its_coverage_data_out_of_the_app_directory_and_removes_it(self):
        # /app is read-only in the image: the data file goes to a directory of its own under
        # TMPDIR, which the role removes when it ends.
        self.suite("unit")
        self.suite("property")
        self.stub_python('#!/bin/sh\nprintf \'%s\\n\' "$COVERAGE_FILE" >> "$STUB_LOG"\n')
        result, calls = self.run_role("unit")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(set(calls)), 1, calls)
        data = Path(calls[0])
        self.assertTrue(data.is_absolute(), data)
        self.assertNotIn(self.app, data.parents)
        self.assertFalse(data.parent.exists(), data.parent)

    def test_unit_declares_no_suite_not_yet_present_and_the_property_suite_holds_a_test(self):
        # Ticket 4.1 (#13), AC6: the one declaration line stays, for a later suite, and names
        # nothing; tests/property is in the tree with a test file.
        declared = DECLARATION.findall(ENTRYPOINT.read_text(encoding="utf-8"))
        self.assertEqual(declared, ['    not_yet_present=""'])
        tests = sorted(path.name for path in (ROOT / "tests" / "property").glob("test_*.py"))
        self.assertIn("test_key_property.py", tests)


@unittest.skipIf(
    importlib.util.find_spec("pytest") is None or importlib.util.find_spec("pytest_cov") is None,
    "pytest or pytest-cov is absent from this interpreter: the native CI jobs run these",
)
class RealPytest(AppTree):
    """The `unit` role with the real pytest and pytest-cov, under the project's pyproject.toml:
    what pytest's exit codes and the coverage report make of each tree."""

    # A module of `eoa` with one branch: a test of covered(True) alone runs every line but takes
    # one of the two branches, so line coverage is 100% (4/4) and line and branch coverage is
    # (4 + 1) / (4 + 2), 83%.
    MODULE = "def covered(flag):\n    if flag:\n        flag = 1\n    return flag\n"

    def setUp(self):
        super().setUp()
        # A wrapper, not a symlink: a symlinked venv interpreter outside its venv loses the
        # venv's packages, pytest among them.
        self.stub_python(f'#!/bin/sh\nexec "{sys.executable}" "$@"\n')
        # The project's own configuration (pythonpath, coverage source, branch, fail_under);
        # the image's PYTHONPATH would put the real /app/src/eoa ahead of the tree's.
        shutil.copy2(PYPROJECT, self.app / "pyproject.toml")
        self.env.pop("PYTHONPATH", None)
        self.write("src/eoa/__init__.py", self.MODULE)

    def write(self, relative, text):
        path = self.app / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def write_test(self, relative, calls):
        self.write(
            relative,
            "from eoa import covered\n\n\ndef test_ok():\n"
            + "".join(f"    covered({flag})\n" for flag in calls),
        )

    def test_a_passing_unit_suite_with_full_coverage_passes_without_a_property_suite(self):
        self.declare_not_yet_present("tests/property")
        self.write_test("tests/unit/test_ok.py", [True, False])
        result, _ = self.run_role("unit")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("1 passed", result.stdout)
        self.assertRegex(result.stdout, r"\nTOTAL +4 +0 +2 +0 +100\.00%")

    def test_a_failing_unit_test_fails(self):
        self.declare_not_yet_present("tests/property")
        self.write_test("tests/unit/test_ok.py", [True, False])
        self.write("tests/unit/test_red.py", "def test_red():\n    assert False\n")
        result, _ = self.run_role("unit")
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("1 failed", result.stdout)

    def test_a_collection_error_fails(self):
        self.declare_not_yet_present("tests/property")
        self.write_test("tests/unit/test_ok.py", [True, False])
        self.write("tests/unit/test_broken.py", "import eoa_no_such_module\n")
        result, _ = self.run_role("unit")
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("ERROR collecting tests/unit/test_broken.py", result.stdout)

    def test_an_existing_suite_that_collects_no_test_fails(self):
        self.declare_not_yet_present("")
        self.write_test("tests/unit/test_ok.py", [True, False])
        self.write("tests/property/conftest.py", "")
        result, _ = self.run_role("unit")
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("1 passed", result.stdout)
        self.assertIn("no tests ran", result.stdout)

    def test_passing_tests_under_the_threshold_fail_on_branch_coverage(self):
        # Every line runs, one branch is never taken: 5/6 = 83% < 85, a failure only because
        # branches are measured (AC3).
        self.declare_not_yet_present("tests/property")
        self.write_test("tests/unit/test_ok.py", [True])
        result, _ = self.run_role("unit")
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("1 passed", result.stdout)
        self.assertRegex(result.stdout, r"\nTOTAL +4 +0 +2 +1 +83\.33%")
        self.assertIn("fail-under=85", result.stdout + result.stderr)

    def test_coverage_adds_up_across_the_suites(self):
        # Each suite takes one branch: neither reaches the threshold alone, both together do.
        self.declare_not_yet_present("")
        self.write_test("tests/unit/test_ok.py", [True])
        self.write_test("tests/property/test_ok.py", [False])
        result, _ = self.run_role("unit")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertRegex(result.stdout, r"\nTOTAL +4 +0 +2 +0 +100\.00%")


class CheckConfiguration(unittest.TestCase):
    """pyproject.toml configures ruff and mypy for the `check` role (ticket 2.4, AC4)."""

    @classmethod
    def setUpClass(cls):
        cls.text = PYPROJECT.read_text(encoding="utf-8")
        cls.tool = tomllib.loads(cls.text)["tool"]

    def test_ruff_targets_py312_and_selects_rules_beyond_the_default(self):
        ruff = self.tool["ruff"]
        self.assertEqual(ruff["target-version"], "py312")
        selected = set(ruff["lint"]["select"])
        # pyflakes (undefined names, unused imports), pycodestyle, import order, bugbear,
        # pyupgrade, and the blanket-ignore checks (PGH, RUF100).
        self.assertLessEqual({"E", "W", "F", "I", "B", "UP", "PGH", "RUF"}, selected)
        self.assertNotIn("ignore", ruff["lint"])
        self.assertNotIn("extend-ignore", ruff["lint"])

    def test_mypy_is_strict_on_eoa_and_the_launcher_helpers_and_reports_missing_imports(self):
        # Ticket 4a.4 (#87), AC2: `files` was src/eoa alone; the two helpers under docker/ join.
        mypy = self.tool["mypy"]
        self.assertEqual(mypy["python_version"], "3.12")
        self.assertIs(mypy["strict"], True)
        self.assertEqual(mypy["files"], TYPED)
        self.assertNotIn("ignore_missing_imports", mypy)
        self.assertIn("ignore-without-code", mypy["enable_error_code"])

    def test_mypy_checks_every_python_file_directly_under_docker(self):
        # A helper added beside hello.py and versions.py cannot stay outside the type check.
        helpers = {path.relative_to(ROOT).as_posix() for path in ROOT.glob("docker/*.py")}
        self.assertTrue(helpers)
        # The one that never runs in the image is type-checked, as strictly, by
        # test_image_inputs.py (#246): `files` is in pyproject.toml, a protected path.
        helpers.remove("docker/image_inputs.py")
        self.assertLessEqual(helpers, set(self.tool["mypy"]["files"]))

    def test_the_comment_above_ruff_names_the_trees_the_check_role_passes(self):
        comment = re.sub(r"\n# ?", " ", self.comment_above(r"\[tool\.ruff\]$"))
        self.assertIn(f"`ruff check {LINTED}`", comment)
        self.assertIn(f"`ruff format --check {LINTED}`", comment)

    def comment_above(self, pattern):
        """The comment lines directly above the one line that matches `pattern`."""
        lines = self.text.splitlines()
        found = [index for index, line in enumerate(lines) if re.match(pattern, line)]
        self.assertEqual(len(found), 1, pattern)
        comments = []
        index = found[0] - 1
        while index >= 0 and lines[index].startswith("#"):
            comments.insert(0, lines[index])
            index -= 1
        return "\n".join(comments)

    def test_every_per_file_ignore_names_its_rules_and_a_reason(self):
        per_file = self.tool["ruff"]["lint"].get("per-file-ignores", {})
        for pattern, rules in per_file.items():
            with self.subTest(pattern=pattern):
                self.assertTrue(rules)
                comment = self.comment_above(rf'"{re.escape(pattern)}"\s*=')
                for rule in rules:
                    self.assertIn(rule, comment)

    def test_every_mypy_override_disables_named_codes_with_a_reason(self):
        for override in self.tool["mypy"].get("overrides", []):
            with self.subTest(module=override["module"]):
                self.assertNotIn("ignore_errors", override)
                self.assertNotIn("ignore_missing_imports", override)
                self.assertTrue(override["disable_error_code"])
                comment = self.comment_above(rf'module = "{re.escape(override["module"])}"')
                for code in override["disable_error_code"]:
                    self.assertIn(code, comment)


class MypyScope(unittest.TestCase):
    """ADR 0010 records what mypy checks and why the tests stay out (ticket 4a.4, #87, AC2)."""

    AMENDED = r"\d{4}-\d{2}-\d{2}"

    @classmethod
    def setUpClass(cls):
        cls.text = ADR_0010.read_text(encoding="utf-8")
        cls.files = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))["tool"]["mypy"]["files"]

    def amendment(self):
        """The one paragraph of the amendment, which is one line of the file."""
        found = re.findall(
            rf"(?m)^\*\*[^*\n]+\*\* \(amended {self.AMENDED}, ticket 4a\.4, #87\)\. .+$", self.text
        )
        self.assertEqual(len(found), 1, found)
        return found[0]

    def test_the_header_dates_the_amendment_and_names_the_ticket(self):
        dated = rf"(?m)^\*\*Amended\*\*: {self.AMENDED} \(ticket 4a\.4, #87\): \S"
        self.assertRegex(self.text.split("## Context")[0], dated)

    def test_the_amendment_names_every_path_mypy_checks(self):
        amendment = self.amendment()
        for path in self.files:
            with self.subTest(path=path):
                self.assertIn(f"`{path}`", amendment)

    def test_the_amendment_names_the_test_trees_left_out_and_what_was_measured(self):
        amendment = self.amendment()
        for tree in ("tests/", "docker/tests/"):
            with self.subTest(tree=tree):
                self.assertIn(f"`{tree}`", amendment)
                self.assertFalse([path for path in self.files if f"{path}/".startswith(tree)])
        self.assertRegex(amendment, r"\d+ errors in \d+ files")


class CoverageConfiguration(unittest.TestCase):
    """pyproject.toml configures the `unit` role's coverage (ticket 2b.1, AC3; ADR 0010)."""

    @classmethod
    def setUpClass(cls):
        cls.text = PYPROJECT.read_text(encoding="utf-8")
        cls.coverage = tomllib.loads(cls.text)["tool"]["coverage"]

    def test_coverage_measures_lines_and_branches_of_eoa(self):
        run = self.coverage["run"]
        self.assertEqual(run["source"], ["eoa"])
        self.assertIs(run["branch"], True)

    def test_fail_under_is_the_configured_coverage_threshold(self):
        config = json.loads((ROOT / ".agents" / "config.json").read_text(encoding="utf-8"))
        self.assertEqual(self.coverage["report"]["fail_under"], config["coverage_threshold"])
        self.assertEqual(self.coverage["report"]["fail_under"], 85)
        # coverage compares the total rounded to `precision` places: with the default 0, 84.6%
        # would round up to 85 and pass.
        self.assertGreaterEqual(self.coverage["report"].get("precision", 0), 2)

    def test_every_omitted_file_exists_and_has_a_reason(self):
        lines = self.text.splitlines()
        for path in self.coverage["run"].get("omit", []):
            with self.subTest(path=path):
                self.assertTrue((ROOT / path).is_file(), path)
                found = [
                    index
                    for index, line in enumerate(lines)
                    if line.strip().startswith(f'"{path}"')
                ]
                self.assertEqual(len(found), 1, path)
                self.assertRegex(lines[found[0] - 1].strip(), r"^# \S")


class ServiceRole(AppTree):
    """`service <name>`: a tool service of ticket 2.1, `python -m eoa.services.<name>`."""

    def setUp(self):
        super().setUp()
        # Arguments only: the role keeps the caller's directory, which macOS reports resolved
        # (/private/var for /var), so a logged working directory would differ from self.root.
        self.stub_python(STUB)

    def test_service_runs_each_tool_service_module(self):
        for name in ("payments", "email"):
            with self.subTest(service=name):
                self.log.unlink(missing_ok=True)
                result, calls = self.run_role("service", name)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(calls, [f"-m eoa.services.{name}"])

    def test_service_forwards_its_arguments_such_as_the_health_check(self):
        result, calls = self.run_role("service", "email", "health")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls, ["-m eoa.services.email health"])

    def test_service_refuses_a_name_that_is_not_a_tool_service(self):
        for name in ("ledger", "launch", "payments.app", "../x"):
            with self.subTest(service=name):
                result, calls = self.run_role("service", name)
                self.assertEqual(result.returncode, 64, result.stdout)
                self.assertIn("payments", result.stderr)
                self.assertEqual(calls, [])

    def test_service_needs_a_name(self):
        result, calls = self.run_role("service")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(calls, [])


class AgentHostRole(AppTree):
    """`agent-host`: the agent host of ticket 2.3, `python -m eoa.runtime.agent_host`."""

    def setUp(self):
        super().setUp()
        self.stub_python(STUB)

    def test_agent_host_serves_the_agent_host_module(self):
        result, calls = self.run_role("agent-host")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls, ["-m eoa.runtime.agent_host"])

    def test_agent_host_forwards_health_and_launch(self):
        # `health` is the Compose healthcheck; `launch <command>` is the all-in-one startup.
        for args in (["health"], ["launch", "/app/docker/entrypoint.sh", "it", "-x"]):
            with self.subTest(args=args):
                self.log.unlink(missing_ok=True)
                result, calls = self.run_role("agent-host", *args)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(calls, [" ".join(["-m eoa.runtime.agent_host", *args])])


class AppRole(AppTree):
    """`app`: the web application of ticket 5.5 (#169), `python -m eoa.app`."""

    def setUp(self):
        super().setUp()
        self.stub_python(STUB)

    def test_app_serves_the_application(self):
        result, calls = self.run_role("app")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls, ["-m eoa.app"])

    def test_app_returns_the_status_of_the_application(self):
        # It refuses to start without a password, a host list or a peer's address.
        self.stub_python("#!/bin/sh\nexit 1\n")
        result, _ = self.run_role("app")
        self.assertEqual(result.returncode, 1)

    def test_the_header_and_the_unknown_role_s_list_name_it(self):
        result, _ = self.run_role("no-such-role")
        self.assertRegex(result.stderr, r"\(.*\bapp\b.*\)")
        header = ENTRYPOINT.read_text(encoding="utf-8").split("set -euo pipefail")[0]
        role = header.split("#   app ")[1].split("#   runner ")[0]
        for wanted in ("python -m eoa.app", "PGPASSWORD", "EOA_APP_HOSTS", "make app-up"):
            with self.subTest(wanted=wanted):
                self.assertIn(wanted, role)


class RunnerRole(AppTree):
    """`runner <command>`: the Compose runner runs the command it is given, as itself."""

    def test_runner_runs_its_command_with_its_arguments(self):
        self.stub_python(STUB)
        result, calls = self.run_role("runner", "python", "-m", "eoa.runtime.agent_host", "health")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls, ["-m eoa.runtime.agent_host health"])

    def test_runner_names_the_agent_host_role_among_the_roles(self):
        result, _ = self.run_role("no-such-role")
        self.assertEqual(result.returncode, 64)
        self.assertIn("agent-host", result.stderr)
        self.assertIn("runner", result.stderr)


class MatrixRole(AppTree):
    """`matrix <name> [options]`: the harness of ticket 3.2, `python -m eoa.harness matrix`.

    `make matrix` and `make cell` run it in the Compose stack's runner; `allinone matrix` runs it
    beside the stack's processes (docker/allinone.sh). The harness itself refuses to run
    without EOA_GIT_SHA (tests/unit/harness/test_run.py)."""

    def setUp(self):
        super().setUp()
        self.stub_python(STUB)

    def test_matrix_runs_the_harness_with_its_arguments(self):
        result, calls = self.run_role("matrix", "smoke", "--shard", "3/8", "--prefix", "p1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls, ["-m eoa.harness matrix smoke --shard 3/8 --prefix p1"])

    def test_matrix_forwards_a_cell(self):
        result, calls = self.run_role("matrix", "baseline", "--cell", "sync/none/T4")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls, ["-m eoa.harness matrix baseline --cell sync/none/T4"])

    def test_matrix_needs_the_name_of_a_matrix(self):
        result, calls = self.run_role("matrix")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("matrix needs", result.stderr)
        self.assertEqual(calls, [])

    def test_matrix_returns_the_harness_status(self):
        # 1: a run off its cell's expectation, or failed; 2: the shard could not be run; 70: an
        # error of the harness itself.
        for status in (1, 2, 70):
            with self.subTest(status=status):
                self.stub_python(f"#!/bin/sh\nexit {status}\n")
                result, _ = self.run_role("matrix", "smoke")
                self.assertEqual(result.returncode, status)

    def test_the_roles_named_for_an_unknown_role_include_matrix(self):
        result, _ = self.run_role("no-such-role")
        self.assertEqual(result.returncode, 64)
        self.assertRegex(result.stderr, r"\(.*\bmatrix\b.*\)")

    def test_the_header_describes_the_matrix_role(self):
        header = ENTRYPOINT.read_text(encoding="utf-8").split("set -euo pipefail")[0]
        self.assertRegex(header, r"(?m)^#   matrix <name> ")
        self.assertIn("EOA_GIT_SHA", header)
        # The image digest of every result (the story of ticket 3.2): the caller's to set.
        self.assertIn("EOA_IMAGE_ID", header)
        self.assertIn("The caller sets the commit and the image id, never this script", header)
        self.assertIn("with 70 on an error of the", header)
        body = ENTRYPOINT.read_text(encoding="utf-8").split("set -euo pipefail")[1]
        self.assertNotRegex(body, r"EOA_(GIT_SHA|IMAGE_ID)")
        # The role gives the harness no file: the image's own matrix file is its default.
        self.assertIn("/app/experiments/matrix.yaml", header)

    def test_the_header_says_which_run_directories_are_results(self):
        # For whoever copies the runs out of the role's root (ticket 3.3, #75, under
        # all-in-one; the Makefile under Compose): only a run directory with its verdict.
        text = ENTRYPOINT.read_text(encoding="utf-8").split("set -euo pipefail")[0]
        role = text.split("#   matrix <name> ")[1].split("#   versions ")[0]
        role = re.sub(r"\s*\n#\s*", " ", role)
        self.assertIn("only the run directories that hold a verdict.json are results", role)
        self.assertIn("a prefix is used once", role)

    def test_matrix_names_no_matrix_file_of_its_own(self):
        result, calls = self.run_role("matrix", "smoke")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls, ["-m eoa.harness matrix smoke"])


class BenchRole(AppTree):
    """`bench [options]`: the benchmark of ticket 4c.1 (#16), `python -m eoa.harness.bench`.

    `make bench` runs it in the Compose stack's runner; `allinone bench` runs it beside the
    stack's processes (docker/allinone.sh). The benchmark itself refuses to run without
    EOA_GIT_SHA and EOA_IMAGE_ID (tests/unit/harness/test_bench.py)."""

    def setUp(self):
        super().setUp()
        self.stub_python(STUB)

    def test_bench_alone_runs_the_benchmark_with_its_own_counts(self):
        # No count is named here: the full counts are the benchmark's defaults.
        result, calls = self.run_role("bench")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls, ["-m eoa.harness.bench"])

    def test_bench_forwards_its_arguments(self):
        result, calls = self.run_role("bench", "--calls", "5", "--repetitions", "2", "--root", "/r")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls, ["-m eoa.harness.bench --calls 5 --repetitions 2 --root /r"])

    def test_bench_returns_the_benchmarks_status(self):
        # 1: the measurement failed; 2: the benchmark could not be carried out; 70: an error
        # of the benchmark itself.
        for status in (1, 2, 70):
            with self.subTest(status=status):
                self.stub_python(f"#!/bin/sh\nexit {status}\n")
                result, _ = self.run_role("bench")
                self.assertEqual(result.returncode, status)

    def test_the_roles_named_for_an_unknown_role_include_bench(self):
        result, _ = self.run_role("no-such-role")
        self.assertEqual(result.returncode, 64)
        self.assertRegex(result.stderr, r"\(.*\bbench\b.*\)")

    def test_the_header_describes_the_bench_role(self):
        text = ENTRYPOINT.read_text(encoding="utf-8").split("set -euo pipefail")[0]
        self.assertRegex(text, r"(?m)^#   bench \[--calls <n>\] \[--repetitions <n>\] \[--prefix ")
        role = text.split("#   bench [")[1].split("#   matrix <name> ")[0]
        role = re.sub(r"\s*\n#\s*", " ", role)
        for wanted in (
            "python -m eoa.harness.bench",
            "5 repetitions of 200",
            "none, client, server and both",
            "experiments/bench/<prefix>/",
            "EOA_GIT_SHA",
            "EOA_IMAGE_ID",
            "a prefix is used once",
            "Ends with 1 when",
            "with 70 on an error of the benchmark itself",
        ):
            with self.subTest(wanted=wanted):
                self.assertIn(wanted, role)


class ItRole(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        bin_dir = self.root / "bin"
        bin_dir.mkdir()
        python = bin_dir / "python"
        python.write_text(STUB, encoding="utf-8")
        python.chmod(python.stat().st_mode | stat.S_IXUSR)
        self.app = self.root / "app"
        (self.app / "docker").mkdir(parents=True)
        self.entrypoint = self.app / "docker" / "entrypoint.sh"
        shutil.copy2(ENTRYPOINT, self.entrypoint)
        self.log = self.root / "python.log"
        self.env = {key: value for key, value in os.environ.items() if key != "EOA_PG_DSN"}
        self.env.update(PATH=f"{bin_dir}{os.pathsep}{os.environ['PATH']}", STUB_LOG=str(self.log))

    def with_tests(self):
        (self.app / "tests" / "integration").mkdir(parents=True)

    def run_it(self, **env):
        result = subprocess.run(
            ["bash", str(self.entrypoint), "it"],
            capture_output=True,
            text=True,
            env=dict(self.env, **env),
            check=False,
        )
        calls = self.log.read_text(encoding="utf-8").splitlines() if self.log.exists() else []
        return result, calls

    def test_it_fails_naming_the_dsn_when_it_is_unset(self):
        self.with_tests()
        result, calls = self.run_it()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("EOA_PG_DSN", result.stderr)
        self.assertFalse([call for call in calls if "pytest" in call], calls)

    def test_it_fails_naming_the_dsn_when_it_is_empty(self):
        self.with_tests()
        result, calls = self.run_it(EOA_PG_DSN="")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("EOA_PG_DSN", result.stderr)
        self.assertFalse([call for call in calls if "pytest" in call], calls)

    def test_it_fails_when_the_integration_tests_are_missing(self):
        result, calls = self.run_it(EOA_PG_DSN=DSN)
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("tests/integration", result.stderr)
        self.assertNotIn("passed", result.stdout)
        self.assertFalse([call for call in calls if "pytest" in call], calls)

    def test_it_runs_hello_then_the_integration_tests(self):
        self.with_tests()
        result, calls = self.run_it(EOA_PG_DSN=DSN)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            calls, [f"{self.app}/docker/hello.py", f"-m pytest {self.app}/tests/integration"]
        )


if __name__ == "__main__":
    unittest.main()
