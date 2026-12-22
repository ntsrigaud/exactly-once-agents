"""Checks of the Makefile's image and Compose targets: ticket 1.1, AC4 (ADR 0009).

Every Compose command names an `eoa-` project and the file under deploy/, the one form the
command policy exempts (ADR 0003), and `it-down` fails while any container, network or volume
of the project remains. `make -n` prints the recipes without running them.
"""

import re
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def recipe(target, *variables):
    result = subprocess.run(
        ["make", "--no-print-directory", "-n", "-C", str(ROOT), target, *variables],
        capture_output=True, text=True, check=True,
    )
    return result.stdout


def compose_lines(text):
    return [line for line in text.splitlines() if "docker compose" in line]


class MakeTargets(unittest.TestCase):
    def test_compose_targets_exist(self):
        for target in ("it-up", "it-down", "it", "image", "image-check", "docker-test", "lock"):
            with self.subTest(target=target):
                recipe(target)

    def test_compose_commands_name_an_eoa_project_and_the_deploy_file(self):
        for target in ("it-up", "it-down", "it"):
            lines = compose_lines(recipe(target))
            self.assertTrue(lines, target)
            for line in lines:
                with self.subTest(target=target, line=line):
                    self.assertRegex(
                        line, r"docker compose -p eoa-[a-z0-9][a-z0-9_-]* -f deploy/compose\.yaml ")

    def test_project_name_follows_the_it_id(self):
        lines = compose_lines(recipe("it-up", "IT_ID=s42"))
        self.assertIn("-p eoa-it-s42 ", lines[0])

    def test_it_up_waits_for_every_service_to_be_healthy(self):
        self.assertRegex(recipe("it-up"), r" up --detach --wait\b")

    def test_it_up_uses_the_image_tagged_with_the_commit(self):
        text = recipe("it-up", "EOA_TAG=abc123")
        self.assertIn("-t eoa-app:abc123 ", text)
        self.assertIn("EOA_TAG=abc123 docker compose", text)

    def test_it_down_removes_volumes_and_orphans_then_checks_for_leftovers(self):
        text = recipe("it-down", "IT_ID=s42")
        self.assertRegex(text, r" down --volumes --remove-orphans\b")
        for kind in ("ps -a", "network ls", "volume ls"):
            with self.subTest(kind=kind):
                self.assertRegex(
                    text, rf"docker {kind} -q --filter label=com\.docker\.compose\.project=eoa-it-s42")

    def test_it_takes_the_stack_down_whatever_the_outcome(self):
        text = recipe("it")
        self.assertIn(" exec -T runner /app/docker/entrypoint.sh it", text)
        self.assertRegex(text, re.compile(r"it-down.*exit", re.S))

    def test_quality_gates_are_unchanged(self):
        self.assertIn("python3 -m unittest discover -s .agents/policy/tests", recipe("test"))
        self.assertIn("./scripts/sync-claude-skills.sh --check", recipe("lint"))

    def test_gate_targets_keep_the_template_checks(self):
        # Ticket 2b.1, AC2: the configured test gate still runs the template's policy tests,
        # and the lint gate the template's lint, wherever the project's checks run.
        for actions in ("GITHUB_ACTIONS=", "GITHUB_ACTIONS=true"):
            with self.subTest(variables=actions):
                self.assertIn("python3 -m unittest discover -s .agents/policy/tests",
                              recipe("gate-test", actions))
                self.assertIn("./scripts/sync-claude-skills.sh --check",
                              recipe("gate-lint", actions))

    def test_coverage_reads_coverage_threshold(self):
        # The Quality Gate warns when a `make` coverage_command's Makefile never names
        # coverage_threshold; this one compares it with pyproject.toml's fail_under.
        self.assertIn("coverage_threshold", recipe("coverage", "GITHUB_ACTIONS=true"))


if __name__ == "__main__":
    unittest.main()
