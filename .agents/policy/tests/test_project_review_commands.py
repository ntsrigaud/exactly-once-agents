"""The lines this project's Reviewer runs for the configured gates (ticket 4a.7, #90).

A read-only agent runs a configured gate only as its whole line and a `review_commands` entry
only as the entry's words (template ADR 0016). `make gate-test` runs past the foreground limit
(`agent-delivery` Section 7, Local gates in parts), so its parts must be lines the Reviewer may
run: the policy suite as `python3 -m unittest` parts, which the allowlist runs as they are, and
the `gate-unit` stage, which needs an entry. `make coverage` is `coverage-threshold` and that
same stage, so the two entries also cover it without a second run of the stage.

This is a project file, like test_project_policy.py: the template's manifest does not list it.
The module loads the project's policy file by path and this checkout's config, the pair the
hook judges a Reviewer's line with.

Run: python3 -m unittest discover -s .agents/policy/tests -p 'test_project_review_commands.py'
"""
import json
import os
import re
import subprocess
import sys
import unittest
from pathlib import Path

POLICY_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(POLICY_DIR))

import policy  # noqa: E402

ROOT = POLICY_DIR.parents[1]
PROJECT_FILE = POLICY_DIR / "project_policy.py"
MAKEFILE = (ROOT / "Makefile").read_text(encoding="utf-8")

# The entries, in the order docs/testing.md gives them.
LINES = ["make docker-test", "make gate-unit", "make coverage-threshold"]
# One of the parts `agent-delivery` Section 7 names for the policy suite.
POLICY_PART = "python3 -m unittest discover -s .agents/policy/tests -p 'test_ag*.py'"
# On a host (no GITHUB_ACTIONS) the gates name these stages.
HOST_STAGE = {"$(GATE_CHECK)": "gate-check", "$(GATE_UNIT)": "gate-unit"}
# The one docker call a listed line may make: a gate stage built with a cache-only output.
GATE_BUILD = re.compile(r"^docker buildx build -f docker/Dockerfile --progress=plain "
                        r"--output type=cacheonly --no-cache-filter (gate-[a-z]+) --target \1 \.$")
# The one other docker line a listed line may hold: the BuildKit presence check a host gate runs
# before its build (#88), as the Makefile's GATE_BUILDKIT writes it. `docker buildx version`
# reads the plugin's version and makes or starts nothing; on failure the line only prints its
# message and exits. The whole line is pinned, message included, so nothing can ride on it.
GATE_BUILDKIT = re.compile(
    r"^docker buildx version > /dev/null \|\| \{ echo \"gate-[a-z]+: "
    + re.escape(r"the host gates need BuildKit with the buildx plugin, and \`docker buildx "
                r"version\` failed: install or enable docker buildx (docs/testing.md, The Tiers)")
    + r"\" >&2; exit 1; \}$")


def prerequisites(target):
    """The prerequisites of the Makefile's `target`, as a host resolves them."""
    rule = re.search(rf"(?m)^{re.escape(target)}:(.*)$", MAKEFILE)
    if rule is None:
        raise AssertionError(f"the Makefile has no rule for {target}")
    return [HOST_STAGE.get(word, word) for word in rule.group(1).split()]


class ReviewerGateLinesTest(unittest.TestCase):
    """AC1: `review_commands` lists the lines that let a Reviewer run the configured gates."""

    @classmethod
    def setUpClass(cls):
        cls.config = json.loads((ROOT / ".agents" / "config.json").read_text(encoding="utf-8"))
        cls.project = policy.load_project_policy(PROJECT_FILE)

    def decide(self, command):
        return policy.evaluate(command, self.config, project=self.project, agent="reviewer")

    def assert_allowed(self, command):
        decision = self.decide(command)
        self.assertEqual(decision.action, "allow", f"{command}: {decision.reason}")

    def assert_denied(self, command):
        self.assertEqual(self.decide(command).action, "deny", command)

    def test_review_commands_lists_the_lines(self):
        self.assertEqual(self.config["review_commands"], LINES)

    def test_the_reviewer_may_run_each_listed_line(self):
        for line in LINES:
            with self.subTest(line=line):
                self.assert_allowed(line)
                self.assert_allowed(f"time {line}")

    def test_the_lint_and_coverage_gates_run_whole(self):
        # Both fit the limit (docs/testing.md gives the wall times), so they need no entry: a
        # configured gate runs as its whole line.
        self.assertEqual(self.config["lint_command"], "make gate-lint")
        self.assertEqual(self.config["coverage_command"], "make coverage")
        for gate in ("make gate-lint", "make coverage"):
            with self.subTest(gate=gate):
                self.assert_allowed(gate)

    def test_the_parts_of_the_test_gate_are_lines_the_reviewer_may_run(self):
        self.assertEqual(self.config["test_command"], "make gate-test")
        self.assertEqual(prerequisites("gate-test"), ["test", "gate-unit"])
        # `test` is the policy suite, run as the template's unittest parts.
        self.assertIn("python3 -m unittest discover -s .agents/policy/tests", MAKEFILE)
        self.assert_allowed(POLICY_PART)
        self.assertIn("make gate-unit", self.config["review_commands"])
        self.assert_allowed("make gate-unit")

    def test_the_coverage_gate_is_two_listed_lines(self):
        # So a Reviewer that ran `make gate-unit` for the test gate runs no stage twice.
        stages = prerequisites("coverage")
        self.assertEqual(stages, ["coverage-threshold", "gate-unit"])
        for stage in stages:
            with self.subTest(stage=stage):
                self.assertIn(f"make {stage}", self.config["review_commands"])

    def test_a_listed_line_is_the_whole_line(self):
        for line in ("make gate-unit EOA_TAG=mine", "make gate-unit | tail -n 5",
                     "make gate-unit > /tmp/gate-unit.log", "make gate-unit 2>&1",
                     "make -n gate-unit", "make coverage-threshold gate-unit"):
            with self.subTest(line=line):
                self.assert_denied(line)

    def test_an_entry_is_one_make_target_with_no_pattern(self):
        for line in self.config["review_commands"]:
            with self.subTest(line=line):
                self.assertRegex(line, r"^make [a-z][a-z-]*$")

    def test_no_listed_line_makes_an_image_or_starts_a_stack(self):
        commit_targets = re.search(r"(?m)^COMMIT_TARGETS := (.*)$", MAKEFILE).group(1).split()
        self.assertIn("image", commit_targets)
        env = {name: value for name, value in os.environ.items()
               if name not in ("GITHUB_ACTIONS", "MAKEFLAGS", "MAKELEVEL")}
        for line in self.config["review_commands"]:
            target = line.split()[1]
            with self.subTest(line=line):
                self.assertNotIn(target, commit_targets + ["lock", "it-down"])
                recipe = subprocess.run(["make", "-n", target], cwd=ROOT, env=env, text=True,
                                        capture_output=True, check=True).stdout
                # A recipe line that calls docker is the cache-only build or the read-only
                # BuildKit check, each in its pinned form: `docker run`, `docker compose` and a
                # build that loads or tags an image match neither.
                for call in recipe.splitlines():
                    if "docker" in call.replace("docker/tests", ""):
                        self.assertTrue(GATE_BUILD.search(call) or GATE_BUILDKIT.search(call),
                                        f"{line}: a docker call that is neither the cache-only "
                                        f"build nor the BuildKit check: {call}")

    def test_the_pinned_docker_lines_accept_nothing_wider(self):
        check = ('docker buildx version > /dev/null || { echo "gate-unit: the host gates need '
                 'BuildKit with the buildx plugin, and \\`docker buildx version\\` failed: '
                 'install or enable docker buildx (docs/testing.md, The Tiers)" >&2; exit 1; }')
        build = ("docker buildx build -f docker/Dockerfile --progress=plain "
                 "--output type=cacheonly --no-cache-filter gate-unit --target gate-unit .")
        self.assertRegex(check, GATE_BUILDKIT)
        self.assertRegex(build, GATE_BUILD)
        for call in ("docker buildx version",
                     "docker buildx version > /dev/null || docker compose up -d",
                     check + " && docker run eoa-app",
                     check.replace("exit 1; }", "docker compose up -d; exit 1; }"),
                     check.replace("failed:", "failed: $(docker run eoa-app)"),
                     "docker run --rm eoa-app",
                     "docker compose -f deploy/compose.yaml up -d",
                     build.replace("--output type=cacheonly", "--load"),
                     build + " --tag eoa-app:dev",
                     build.replace("--target gate-unit", "--target app")):
            with self.subTest(call=call):
                self.assertIsNone(GATE_BUILD.search(call))
                self.assertIsNone(GATE_BUILDKIT.search(call))

    def test_the_targets_that_build_the_image_stay_denied(self):
        for line in ("make image", "make image-check", "make unit", "make check", "make it-up",
                     "make matrix", "make cell CELL=sync/none/T4", "make lock"):
            with self.subTest(line=line):
                self.assert_denied(line)


class TestingGuideTest(unittest.TestCase):
    """docs/testing.md names the Reviewer's lines, so the list and the guide change together."""

    def test_the_guide_names_every_line_in_its_reviewer_section(self):
        guide = (ROOT / "docs" / "testing.md").read_text(encoding="utf-8")
        section = re.search(r"(?ms)^## The Gates a Reviewer Runs\n(.*?)(?=^## |\Z)", guide)
        self.assertIsNotNone(section, "docs/testing.md has no '## The Gates a Reviewer Runs'")
        for line in LINES + ["make gate-lint", "make coverage", "make gate-test"]:
            with self.subTest(line=line):
                self.assertIn(f"`{line}`", section.group(1))


if __name__ == "__main__":
    unittest.main()
