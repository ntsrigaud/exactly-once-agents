"""Tests for the stop-and-ask rule on a stale engine (#611).

Live smoke uses an engine that is already running. When new code reaches it only through a reload,
the agent stops and asks the Lead or the maintainer; it never recreates the container itself, and
unit evidence alone is acceptable until a human refreshes the engine. The rule has one home, the
Shared Infrastructure part of `docker-operations`, and the Implementer's role definition points
to it. A project's own recreate targets are denied in `project_policy.py`, with the pattern the
skill documents, which this test runs through the policy.

Run: python3 -m unittest discover -s .agents/policy/tests -v
"""
import re
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import policy  # noqa: E402
from skill_text import skill_text  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[3]
IMPLEMENTER = REPO_ROOT / ".claude" / "agents" / "implementer.md"
HEADING = "### Live Evidence on a Shared Engine"


def live_section():
    text = skill_text("docker-operations")
    match = re.search(rf"^{re.escape(HEADING)}\n(.*?)(?=^#{{2,3}} |\Z)", text,
                      re.MULTILINE | re.DOTALL)
    if match is None:
        raise AssertionError(f"docker-operations has no '{HEADING}' section")
    return match.group(1)


class StopAndAskRuleTest(unittest.TestCase):
    def test_the_skill_states_the_stop_and_ask_rule(self):
        section = live_section()
        for phrase in ("already running", "stop and ask the Lead or the maintainer",
                       "`docker compose up --force-recreate`", "`make <target>-recreate`",
                       "Unit evidence alone is acceptable", "never authorizes"):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, section)

    def test_the_implementer_points_to_the_rule(self):
        text = IMPLEMENTER.read_text(encoding="utf-8")
        self.assertIn("`docker-operations`, Live Evidence on a Shared Engine", text)
        self.assertNotIn("--force-recreate", text)

    def test_the_documented_recreate_commands_are_denied(self):
        # The golden case of #611: live smoke needs new node code and the engine is stale.
        for command in ("docker compose up -d --force-recreate comfyui-engine",
                        "docker restart comfyui-engine", "docker container restart comfyui-engine"):
            with self.subTest(command=command):
                decision = policy.evaluate(command, {}, agent="implementer", project=None)
                self.assertEqual(decision.action, "deny")


class ProjectRecreateTargetTest(unittest.TestCase):
    def test_the_documented_project_policy_denies_recreate_targets(self):
        blocks = re.findall(r"```python\n(.*?)```", live_section(), re.DOTALL)
        self.assertEqual(len(blocks), 1)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "project_policy.py"
            path.write_text(blocks[0], encoding="utf-8")
            project = policy.load_project_policy(path)
        for command, expected in (("make engine-recreate", "deny"), ("make recreate", "deny"),
                                  ("make -C infra engine-recreate", "deny"),
                                  ("make test", "allow"), ("make lint", "allow")):
            with self.subTest(command=command):
                self.assertEqual(policy.evaluate(command, {}, project=project).action, expected)


if __name__ == "__main__":
    unittest.main()
