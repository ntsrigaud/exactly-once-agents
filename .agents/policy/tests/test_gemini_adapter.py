"""Tests for `GEMINI.md` Antigravity reviewer procedure (#830, template ADR 0063 and 0065).

`GEMINI.md` is the Antigravity adapter (template ADR 0004), the counterpart of `CLAUDE.md`. These tests confirm the one supported paths for a recorded
review under AGY and that no unsupported binding or MAINTAINER-VERDICT posting is advised.

Run: python3 -m unittest discover -s .agents/policy/tests -p 'test_gemini_adapter.py'
"""
import os
import re
import subprocess
import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
GEMINI = REPO_ROOT / "GEMINI.md"


def gemini_text():
    return GEMINI.read_text(encoding="utf-8")


def section(title):
    """The body of a `## N. title` section through the next `## ` heading."""
    match = re.search(rf"^## \d+\. {re.escape(title)}\n\n(.*?)(?=\n## |\Z)",
                      gemini_text(), re.MULTILINE | re.DOTALL)
    return match.group(1) if match else ""


def hooks_review_block():
    """The Role launcher and Review verdicts paragraphs under Hooks and Permissions."""
    hooks = section("Hooks and Permissions")
    start = hooks.find("**Role launcher**")
    end = hooks.find("**Hook working directory**")
    return hooks[start:end] if start != -1 and end != -1 else hooks


class GeminiAdapterTest(unittest.TestCase):
    def setUp(self):
        self.text = gemini_text()
        self.reviews = section("Reviews")
        self.verdicts = hooks_review_block()

    def test_gemini_md_states_the_agy_role_launcher(self):
        for phrase in ("scripts/agent_launch.py", "start --runtime agy", "wait", "--timeout 540",
                       "status", "stop", "print_timeout"):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, self.verdicts)

    def test_launched_reviewer_gets_recorded_verdict_and_read_only(self):
        for phrase in ("REVIEW-VERDICT", "read_only_agents", ".agents/worktrees",
                       'runtime: "antigravity"'):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, self.verdicts)

    def test_unbound_agy_sessions_still_cannot_post_a_recorded_verdict(self):
        for phrase in ("`verdict_provenance`", "unbound session", "invoke_subagent"):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, self.text)
        self.assertIn("merges the PR by hand", self.reviews)

    def test_names_claude_code_reviewer_fallback(self):
        self.assertIn("Claude Code", self.verdicts)
        self.assertIn(".claude/agents/reviewer.md", self.reviews)

    def test_maintainer_verdict_no_longer_counts_without_posting_it(self):
        self.assertIn("no longer counts", self.reviews)
        self.assertNotRegex(self.verdicts, r"(?i)\bpost\b[^.\n]{0,40}MAINTAINER-VERDICT")
        self.assertNotRegex(self.reviews, r"(?i)\bpost\b[^.\n]{0,40}MAINTAINER-VERDICT")

    def test_review_verdicts_reject_prompt_prefix_binding(self):
        self.assertRegex(self.verdicts, r"[Nn]ever bind.*prompt prefix")
        self.assertRegex(self.verdicts, r"forgeable")
        self.assertNotRegex(self.verdicts,
                            r"(?i)(?:use|through|via)\s+a?\s*prompt.?prefix\s+to\s+bind")

    def test_review_verdicts_forbid_patching_the_adapter(self):
        self.assertIn("Never edit `adapter_agy.py`", self.verdicts)
        self.assertIn("overwritten on template update", self.reviews)


# What scripts/agent_launch.py sets in a launched role's environment: the role variables and
# the runtime's GIT_EDITOR=false (#1089).
LAUNCHED_SET = {
    "AGENT_ROLE": "reviewer", "AGENT_LAUNCH_ID": "0123456789abcdef",
    "AGENTS_HOOK_ROOT": str(REPO_ROOT), "GIT_EDITOR": "false",
}
# Set in the child run below, so that run does not start another.
LAUNCHED_RUN = "POLICY_TESTS_LAUNCHED_RUN"


@unittest.skipIf(os.environ.get(LAUNCHED_RUN), "the launched-environment run itself")
class LaunchedEnvironmentTest(unittest.TestCase):
    """This module passes inside a role the launcher started as it does outside (#1206)."""

    def test_the_module_passes_in_a_launched_roles_environment(self):
        env = dict(os.environ, **LAUNCHED_SET, **{LAUNCHED_RUN: "1"})
        result = subprocess.run(
            [sys.executable, "-m", "unittest", Path(__file__).stem],
            cwd=Path(__file__).parent, env=env, capture_output=True, text=True, timeout=170)
        self.assertEqual(result.returncode, 0, result.stderr[-4000:])


if __name__ == "__main__":
    unittest.main()