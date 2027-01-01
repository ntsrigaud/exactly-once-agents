"""The Makefile as a list of commands (#246, AC1, AC6, AC7 and AC8): `make` shows the few that a
person types, and every other target says who calls it.

Run: make docker-test
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import unittest
from pathlib import Path

import clean_environment  # noqa: F401
from test_testing_guide import RULE, makefile_targets

ROOT = Path(__file__).resolve().parents[2]
GROUPS = ["The shop", "Checks", "The experiment", "Maintenance"]
# What `make help` listed before #246: none is removed, since accepted ADRs name them.
BEFORE = (
    "gate-lint gate-test coverage lint test docker-test lock image image-check unit check it-up it"
    " it-down matrix cell bench llm-pins llm-image llm-eval-orders llm-retention app-up app-down"
)


def make(*words: str) -> str:
    command = ["make", "--no-print-directory", "-C", str(ROOT), *words]
    return subprocess.run(command, capture_output=True, text=True, check=True).stdout


class TheHelp(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.makefile = (ROOT / "Makefile").read_text(encoding="utf-8")
        cls.help = make("help").splitlines()
        cls.shown = [line.split()[0] for line in cls.help if line.startswith("  ")]

    def test_make_alone_shows_it(self) -> None:
        self.assertEqual(make().splitlines(), self.help)

    def test_it_is_at_most_16_targets_in_four_groups_each_on_one_short_line(self) -> None:
        self.assertLessEqual(len(self.shown), 16)
        self.assertEqual(len(set(self.shown)), len(self.shown))
        self.assertEqual([line for line in self.help if line and line[0] != " "], GROUPS)
        for line in self.help:
            with self.subTest(line):
                self.assertLessEqual(len(line), 80)
                self.assertRegex(line, r"^$|^[A-Z]|^  [a-z-]+ +[A-Z]")

    def test_it_shows_the_commands_of_the_shop_and_that_down_removes_the_data(self) -> None:
        for target in ("build", "up", "restart", "status", "logs", "down"):
            self.assertIn(target, self.shown)
        (down,) = [line for line in self.help if line.startswith("  down ")]
        self.assertRegex(down, r"accounts|data")
        (logs,) = [line for line in self.help if line.startswith("  logs ")]
        self.assertIn("SERVICE=", logs)
        # `restart` builds the application alone: a changed model is `up`'s.
        (restart,) = [line for line in self.help if line.startswith("  restart ")]
        self.assertIn("Build the app if it changed", restart)

    def test_what_it_shows_exists_and_every_other_target_says_who_calls_it(self) -> None:
        targets = makefile_targets(self.makefile)
        self.assertEqual({*self.shown} - targets, set())
        lines = self.makefile.splitlines()
        internal = 0
        for at, line in enumerate(lines):
            rule = RULE.match(line)
            hidden = {*rule.group(1).split()} - {*self.shown, "help"} if rule else set()
            if hidden:
                internal += len(hidden)
                with self.subTest(line):
                    self.assertRegex(lines[at - 1], r"^# Internal: .*(called|run|typed|old name)")
        self.assertEqual(internal, len(targets) - len(self.shown) - 1)

    def test_every_target_of_the_old_list_is_still_there(self) -> None:
        self.assertEqual({*BEFORE.split()} - makefile_targets(self.makefile), set())


class TheNames(unittest.TestCase):
    def test_the_documents_and_the_messages_name_the_new_commands(self) -> None:
        for name in (
            "README.md",
            "docs/testing.md",
            "docker/machine.sh",
            "docker/image_inputs.py",
            "experiments/model/record_run.py",
            "experiments/model/first_request.py",
            "docs/guide-traceability.md",
            "docs/submission/README.md",
            "docs/submission/report.md",
            "scripts/reproduce.sh",
        ):
            with self.subTest(name):
                text = (ROOT / name).read_text(encoding="utf-8")
                self.assertEqual(re.findall(r".*(?:make app-|app-up:|app-down:).*", text), [])

    def test_the_readme_cites_only_targets_that_exist(self) -> None:
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        cited = {*re.findall(r"(?m)(?:^|`|sudo )make ([a-z][a-z-]*)", readme)}
        self.assertLessEqual({"up", "restart", "down"}, cited)
        targets = makefile_targets((ROOT / "Makefile").read_text(encoding="utf-8"))
        self.assertEqual(cited - targets, set())


# What the Makefile reads from the environment on purpose, or takes no setting from: the template's
# switches, which its CI exports; where the gates run; the commit, whose own rule refuses another
# one than the checkout's; and what the shell or `sudo` says of the machine.
KNOWN = {
    *("POLICY_TESTS", "AGENT_POLICY_TESTS_RAN", "AGENT_POLICY_TESTS_SKIPPED"),
    *("GITHUB_ACTIONS", "EOA_GIT_SHA", "EOA_TAG", "MAKECMDGOALS", "TMPDIR", "SUDO_USER"),
}
# What the Makefile gives to every Compose command that needs it.
GIVEN = {"EOA_GIT_SHA", "EOA_TAG", "EOA_IMAGE_ID", "EOA_PG_PASSWORD"}
# Every setting of one of these is refused for all of them, also where one does not read it.
SHOP = {"build", "up", "restart", "status", "logs", "down", "app-up", "app-down"}


class TheSettings(unittest.TestCase):
    """AC9: a target takes its settings from the command line alone, and the Makefile's table says
    which it reads."""

    @classmethod
    def setUpClass(cls) -> None:
        text = (ROOT / "Makefile").read_text(encoding="utf-8")
        cls.code = "\n".join(line for line in text.splitlines() if not line.startswith("#"))
        cls.targets = sorted(makefile_targets(text))
        cls.table = {*re.findall(r"(?m)^USES_(\w+) :=", text)}

    def run_make(self, *words: str, **env: str) -> subprocess.CompletedProcess[str]:
        kept = {key: value for key, value in os.environ.items() if key not in self.table}
        for name in ("GITHUB_ACTIONS", "MAKEFLAGS", "MAKELEVEL"):
            kept.pop(name, None)
        command = ["make", "--no-print-directory", "-C", str(ROOT), "-n", *words]
        return subprocess.run(
            command, env={**kept, **env}, capture_output=True, text=True, check=False
        )

    def test_each_target_refuses_what_it_reads_from_the_environment(self) -> None:
        marks = {name: f"marked-{name.lower().replace('_', '-')}" for name in self.table}
        self.assertGreater(len(marks), 10)
        for target in self.targets:
            with self.subTest(target):
                given = self.run_make(target, *(f"{key}={mark}" for key, mark in marks.items()))
                self.assertEqual(given.returncode, 0, given.stderr)
                read = {key for key, mark in marks.items() if re.search(rf"{mark}\b", given.stdout)}
                if target.startswith("llm-") and "experiments/model/" in given.stdout:
                    read |= {"EOA_LLM_URL", "EOA_LLM_MODEL", "EOA_LLM_ARCH"}
                exported = self.run_make(target, **marks)
                (said,) = re.findall(r"\*\*\* (.*?) comes from the env", exported.stderr) or [""]
                self.assertEqual(exported.returncode, 2 if said else 0, exported.stderr)
                if target in SHOP:
                    self.assertLessEqual(read, {*said.split()})
                else:
                    self.assertEqual(read, {*said.split()})

    def test_an_exported_setting_that_is_empty_is_refused_too(self) -> None:
        result = self.run_make("matrix", SHARD="")
        self.assertEqual((result.returncode, result.stdout), (2, ""))
        self.assertIn("SHARD comes from the environment: unset it", result.stderr)
        self.assertIn("`make matrix SHARD=<value>`", result.stderr)

    def test_the_tests_do_not_depend_on_what_the_caller_exports(self) -> None:
        # One test of each module that runs `make` itself or through test_makefile's class.
        tests = (
            "test_targets.TheExperiment",
            "test_make.MakeTargets",
            "test_makefile.StubDockerRuns.test_it_down_passes_when_nothing_remains",
            "test_app_make.AppTargets.test_status_lists_the_containers_and_says_whether_the_images"
            "_are_current",
            "test_llm_image.TheMakeTargets.test_without_buildx_nothing_is_built_and_the_plugin_is"
            "_named",
            "test_order_eval.TheCommand",
        )
        for test in tests:
            with self.subTest(test):
                done = subprocess.run(
                    [sys.executable, "-m", "unittest", test],
                    cwd=ROOT / "docker" / "tests",
                    env={**os.environ, **dict.fromkeys(self.table, "exported")},
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(done.returncode, 0, done.stderr)

    def test_every_setting_is_in_the_table(self) -> None:
        # One that the Makefile gives a default, or reads and never sets, is the shell's to change.
        assigned = {*re.findall(r"(?m)^(?:[a-z][a-z ]*: |override )?([A-Z]\w*) *:?=", self.code)}
        settable = {*re.findall(r"(?m)^([A-Z]\w*) *\?=", self.code)}
        read = {*re.findall(r"(?<!\$)\$\((?:value )?([A-Z]\w*)\)", self.code)}
        by_the_shell = {*re.findall(r"\$\$\{?([A-Z]\w+)", self.code)}
        found = (settable | (read - assigned) | by_the_shell) - KNOWN
        self.assertLessEqual({"IT_ID", "PYTEST_ARGS", "RUN_PREFIX"}, found)
        self.assertEqual(found - self.table, set())

    def test_the_variables_of_the_compose_files_and_of_the_scripts_are_known(self) -> None:
        for name in ("deploy/compose.yaml", "deploy/compose.app.yaml"):
            text = (ROOT / name).read_text(encoding="utf-8")
            read = {*re.findall(r"\$\{(\w+)", re.sub(r"(?m)#.*$", "", text))}
            self.assertTrue(read, name)
            self.assertEqual(read - self.table - GIVEN, set(), name)
        for name in ("evaluate_orders", "retention"):
            text = (ROOT / f"experiments/model/{name}.py").read_text(encoding="utf-8")
            read = {*re.findall(r'environ(?:\.get\(|\[)"(\w+)"', text)}
            self.assertEqual(read - self.table, set(), name)


class TheExperiment(unittest.TestCase):
    def test_its_targets_build_from_the_commit_at_each_run(self) -> None:
        # AC7: no fingerprint decides here, and the plain build is what it was.
        for target in ("image", "it", "it-up", "matrix", "cell", "bench"):
            with self.subTest(target):
                recipe = make("-n", target, "EOA_TAG=stub", "CELL=sync/none/T4")
                build = "DOCKER_BUILDKIT=1 docker build -f docker/Dockerfile -t eoa-app:stub ."
                self.assertIn(build, recipe.splitlines())
                self.assertNotIn("image_inputs", recipe)
                self.assertNotIn("eoa.inputs", recipe)


if __name__ == "__main__":
    unittest.main()
