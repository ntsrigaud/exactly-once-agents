"""Runs of docker/entrypoint.sh's roles: `it` (ticket 1.4, AC4), `check` and `unit` (ticket 2.4).

`make it` under Compose and the GB10 CI step `allinone it` run the `it` role; `make check` and
`make unit` inside eoa-app, and the native CI jobs on the runner itself, run `check` and `unit`.
The script is copied into a temporary `app/docker/`, as in the image's /app, so the test
directories beside it can be present or missing. A stub `python` logs each call and runs
nothing, except in `RealPytest`, where `python` is the interpreter running these tests.
"""

import importlib.util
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

RUFF = "-m ruff check --no-cache src tests"
MYPY = "-m mypy --cache-dir=/dev/null"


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
        self.env = dict(os.environ, PATH=f"{self.bin_dir}{os.pathsep}{os.environ['PATH']}",
                        STUB_LOG=str(self.log))

    def stub_python(self, text):
        python = self.bin_dir / "python"
        python.write_text(text, encoding="utf-8")
        python.chmod(python.stat().st_mode | stat.S_IXUSR)

    def run_role(self, *args, **env):
        result = subprocess.run(
            ["bash", str(self.entrypoint), *args],
            capture_output=True, text=True, env=dict(self.env, **env), check=False,
            cwd=self.root,
        )
        calls = self.log.read_text(encoding="utf-8").splitlines() if self.log.exists() else []
        return result, calls


class CheckRole(AppTree):
    def setUp(self):
        super().setUp()
        self.stub_python(NATIVE_STUB)

    def test_check_runs_ruff_then_mypy_from_the_app_directory(self):
        result, calls = self.run_role("check")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls, [f"{self.app}|{RUFF}", f"{self.app}|{MYPY}"])

    def test_check_fails_when_ruff_fails_and_still_runs_mypy(self):
        result, calls = self.run_role("check", STUB_FAIL="ruff")
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertEqual(calls, [f"{self.app}|{RUFF}", f"{self.app}|{MYPY}"])

    def test_check_fails_when_mypy_fails(self):
        result, calls = self.run_role("check", STUB_FAIL="mypy")
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertEqual(calls, [f"{self.app}|{RUFF}", f"{self.app}|{MYPY}"])


class UnitRole(AppTree):
    def setUp(self):
        super().setUp()
        self.stub_python(NATIVE_STUB)

    def suite(self, name):
        (self.app / "tests" / name).mkdir(parents=True)

    def test_unit_runs_pytest_on_tests_unit_alone_while_tests_property_is_missing(self):
        self.suite("unit")
        result, calls = self.run_role("unit")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls, [f"{self.app}|-m pytest tests/unit"])
        self.assertIn("tests/property", result.stderr)

    def test_unit_runs_pytest_once_per_suite_and_forwards_its_arguments(self):
        # One run per directory: pytest exits 5 when a run collects no test, so an existing
        # suite that collects nothing fails, even beside a suite that has tests.
        self.suite("unit")
        self.suite("property")
        result, calls = self.run_role("unit", "-x", "-q")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls, [f"{self.app}|-m pytest tests/unit -x -q",
                                 f"{self.app}|-m pytest tests/property -x -q"])

    def test_unit_fails_when_a_suite_fails_and_still_runs_the_other(self):
        self.suite("unit")
        self.suite("property")
        result, calls = self.run_role("unit", STUB_FAIL="tests/unit")
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertEqual(len(calls), 2, calls)

    def test_unit_fails_when_the_property_suite_fails(self):
        self.suite("unit")
        self.suite("property")
        result, _ = self.run_role("unit", STUB_FAIL="tests/property")
        self.assertNotEqual(result.returncode, 0, result.stdout)

    def test_unit_names_each_missing_suite_and_runs_nothing_without_them(self):
        result, calls = self.run_role("unit")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls, [])
        for suite in ("tests/unit", "tests/property"):
            with self.subTest(suite=suite):
                self.assertIn(suite, result.stderr)


@unittest.skipIf(importlib.util.find_spec("pytest") is None,
                 "pytest is absent from this interpreter: the native CI jobs run these")
class RealPytest(AppTree):
    """The `unit` role with the real pytest: what pytest's own exit codes make of each tree."""

    def setUp(self):
        super().setUp()
        # A wrapper, not a symlink: a symlinked venv interpreter outside its venv loses the
        # venv's packages, pytest among them.
        self.stub_python(f'#!/bin/sh\nexec "{sys.executable}" "$@"\n')

    def write(self, relative, text):
        path = self.app / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def test_a_passing_unit_suite_passes_without_a_property_suite(self):
        self.write("tests/unit/test_ok.py", "def test_ok():\n    assert True\n")
        result, _ = self.run_role("unit", "-p", "no:cacheprovider")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("1 passed", result.stdout)

    def test_a_failing_unit_test_fails(self):
        self.write("tests/unit/test_red.py", "def test_red():\n    assert False\n")
        result, _ = self.run_role("unit", "-p", "no:cacheprovider")
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("1 failed", result.stdout)

    def test_a_collection_error_fails(self):
        self.write("tests/unit/test_ok.py", "def test_ok():\n    assert True\n")
        self.write("tests/unit/test_broken.py", "import eoa_no_such_module\n")
        result, _ = self.run_role("unit", "-p", "no:cacheprovider")
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("ERROR collecting tests/unit/test_broken.py", result.stdout)

    def test_an_existing_suite_that_collects_no_test_fails(self):
        self.write("tests/unit/test_ok.py", "def test_ok():\n    assert True\n")
        self.write("tests/property/conftest.py", "")
        result, _ = self.run_role("unit", "-p", "no:cacheprovider")
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("1 passed", result.stdout)
        self.assertIn("no tests ran", result.stdout)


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

    def test_mypy_is_strict_on_src_eoa_and_reports_missing_imports(self):
        mypy = self.tool["mypy"]
        self.assertEqual(mypy["python_version"], "3.12")
        self.assertIs(mypy["strict"], True)
        self.assertEqual(mypy["files"], ["src/eoa"])
        self.assertNotIn("ignore_missing_imports", mypy)
        self.assertIn("ignore-without-code", mypy["enable_error_code"])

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


class RunnerRole(AppTree):
    """`runner <command>`: the Compose runner runs the command it is given, as itself."""

    def test_runner_runs_its_command_with_its_arguments(self):
        self.stub_python(STUB)
        result, calls = self.run_role("runner", "python", "-m", "eoa.runtime.agent_host",
                                      "health")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls, ["-m eoa.runtime.agent_host health"])

    def test_runner_names_the_agent_host_role_among_the_roles(self):
        result, _ = self.run_role("no-such-role")
        self.assertEqual(result.returncode, 64)
        self.assertIn("agent-host", result.stderr)
        self.assertIn("runner", result.stderr)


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
            capture_output=True, text=True, env=dict(self.env, **env), check=False,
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
        self.assertEqual(calls, [f"{self.app}/docker/hello.py",
                                 f"-m pytest {self.app}/tests/integration"])


if __name__ == "__main__":
    unittest.main()
