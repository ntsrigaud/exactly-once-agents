"""The Makefile as a list of commands (#246, AC1, AC6, AC7 and AC8): `make` shows the few that a
person types, and every other target says who calls it.

Run: make docker-test
"""

from __future__ import annotations

import re
import subprocess
import unittest
from pathlib import Path

from test_testing_guide import RULE, cited_targets, makefile_targets

ROOT = Path(__file__).resolve().parents[2]
GROUPS = ["The shop", "Checks", "The experiment", "Maintenance"]
# What `make help` listed before #246: none is removed, since accepted ADRs name them.
BEFORE = (
    "gate-lint gate-test coverage lint test docker-test lock image image-check unit check it-up it"
    " it-down matrix cell bench llm-pins llm-image llm-eval-orders llm-retention app-up app-down"
).split()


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
        self.assertEqual({*BEFORE} - makefile_targets(self.makefile), set())


class TheNames(unittest.TestCase):
    def test_the_documents_and_the_messages_name_the_new_commands(self) -> None:
        for name in (
            "README.md",
            "docs/testing.md",
            "docker/machine.sh",
            "docker/image_inputs.py",
            "experiments/model/record_run.py",
            "experiments/model/first_request.py",
        ):
            with self.subTest(name):
                text = (ROOT / name).read_text(encoding="utf-8")
                self.assertEqual(re.findall(r".*(?:make app-|app-up:|app-down:).*", text), [])

    def test_the_readme_cites_only_targets_that_exist(self) -> None:
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        cited = cited_targets(readme) | {*re.findall(r"(?m)^make ([a-z-]+)", readme)}
        self.assertLessEqual({"up", "restart", "down"}, cited)
        targets = makefile_targets((ROOT / "Makefile").read_text(encoding="utf-8"))
        self.assertEqual(cited - targets, set())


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
