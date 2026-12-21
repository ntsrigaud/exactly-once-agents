"""Tests for the delivery preflight prompt hook (#716).

preflight.py decides, from the prompt text and .agents/config.json, whether a prompt-submit hook
adds the delivery preflight line; adapter_claude_prompt.py is its Claude Code UserPromptSubmit
adapter (https://code.claude.com/docs/en/hooks#userpromptsubmit). The other runtimes' adapters
state whether they wire it.

Run: python3 -m unittest discover -s .agents/policy/tests -p 'test_preflight.py'
"""
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

POLICY_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = POLICY_DIR.parents[1]
sys.path.insert(0, str(POLICY_DIR))

import preflight  # noqa: E402
import runtime_table  # noqa: E402

LINE = ("Delivery preflight: load agent-delivery Section 1 and agile-workflow Section 3 "
        "before acting.")
DELEGATED = {"delivery_mode": "delegated"}


class ContextLineTest(unittest.TestCase):
    def test_the_line_is_the_one_the_ticket_names(self):
        self.assertEqual(preflight.PREFLIGHT_LINE, LINE)

    def test_a_delivery_request_in_delegated_mode_gets_the_line(self):
        prompt = "triage the open issues to start the next milestone"
        self.assertEqual(preflight.context_line(prompt, DELEGATED), LINE)

    def test_prototype_mode_gets_the_line(self):
        self.assertEqual(preflight.context_line("plan the next sprint",
                                                {"delivery_mode": "prototype"}), LINE)

    def test_each_delivery_term_matches_in_any_case(self):
        prompts = ["Triage #12", "let's do some PLANNING", "start Sprint 44", "close the milestone",
                   "implement ticket 43.3", "Implementation of the plan", "run a template update",
                   "update the template to v0.26.0", "we can plan it now"]
        for prompt in prompts:
            with self.subTest(prompt=prompt):
                self.assertEqual(preflight.context_line(prompt, DELEGATED), LINE)

    def test_a_term_inside_another_word_does_not_match(self):
        for prompt in ("explain the planetary model", "the sprinter ran", "templates are nice",
                       "fix the typo in README", "", "   "):
            with self.subTest(prompt=prompt):
                self.assertIsNone(preflight.context_line(prompt, DELEGATED))

    def test_supervised_mode_or_no_mode_adds_nothing(self):
        for config in ({"delivery_mode": "supervised"}, {}, {"delivery_mode": None}):
            with self.subTest(config=config):
                self.assertIsNone(preflight.context_line("plan the next sprint", config))

    def test_preflight_hook_false_adds_nothing(self):
        config = dict(DELEGATED, preflight_hook=False)
        self.assertIsNone(preflight.context_line("plan the next sprint", config))

    def test_a_missing_preflight_hook_defaults_to_on(self):
        self.assertEqual(preflight.context_line("plan the next sprint", DELEGATED), LINE)

    def test_a_malformed_config_or_prompt_adds_nothing(self):
        for config in (None, [], "delegated", {"delivery_mode": ["delegated"]},
                       dict(DELEGATED, preflight_hook="yes")):
            with self.subTest(config=config):
                self.assertIsNone(preflight.context_line("plan the next sprint", config))
        for prompt in (None, 42, ["plan"]):
            with self.subTest(prompt=prompt):
                self.assertIsNone(preflight.context_line(prompt, DELEGATED))

    def test_the_word_list_lives_in_one_place(self):
        # The terms are data in the module, not repeated in the adapter.
        self.assertIn("triage", preflight.DELIVERY_TERMS)
        self.assertIn("template update", preflight.DELIVERY_TERMS)
        adapter = (POLICY_DIR / "adapter_claude_prompt.py").read_text(encoding="utf-8")
        self.assertNotIn("milestone", adapter)


class LoadConfigTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "config.json"

    def test_a_valid_config_is_read(self):
        self.path.write_text(json.dumps(DELEGATED), encoding="utf-8")
        self.assertEqual(preflight.load_config(self.path), DELEGATED)

    def test_a_missing_or_malformed_config_reads_as_empty(self):
        self.assertEqual(preflight.load_config(self.path), {})
        for text in ("{not json", "[1, 2]", "\xff"):
            with self.subTest(text=text):
                self.path.write_text(text, encoding="utf-8")
                self.assertEqual(preflight.load_config(self.path), {})


class ClaudePromptAdapterTest(unittest.TestCase):
    """The adapter runs as Claude Code runs it: a subprocess with the payload on stdin."""

    PROMPT = "triage the open issues to start the next milestone"

    def setUp(self):
        # A copy of the adapter and module under a scratch project, so the config is the test's.
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.policy = self.root / ".agents" / "policy"
        self.policy.mkdir(parents=True)
        for name in ("adapter_claude_prompt.py", "preflight.py"):
            shutil.copy(POLICY_DIR / name, self.policy / name)

    def set_config(self, text):
        (self.root / ".agents" / "config.json").write_text(text, encoding="utf-8")

    def run_hook(self, stdin):
        return subprocess.run([sys.executable, str(self.policy / "adapter_claude_prompt.py")],
                              input=stdin, capture_output=True, text=True, cwd=self.root,
                              timeout=30, check=False)

    @staticmethod
    def payload(prompt, event="UserPromptSubmit"):
        return json.dumps({"session_id": "s", "transcript_path": "/t.jsonl", "cwd": "/w",
                           "permission_mode": "default", "hook_event_name": event,
                           "prompt": prompt})

    def test_a_delivery_request_gets_the_line_as_additional_context(self):
        self.set_config(json.dumps(DELEGATED))
        result = self.run_hook(self.payload(self.PROMPT))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {
            "continue": True,
            "hookSpecificOutput": {"hookEventName": "UserPromptSubmit",
                                   "additionalContext": LINE}})
        self.assertNotIn("triage the open issues", result.stdout + result.stderr)

    def test_no_line_is_silent(self):
        cases = ((json.dumps({"delivery_mode": "supervised"}), self.PROMPT),
                 (json.dumps(DELEGATED), "fix the typo in README"),
                 (json.dumps(dict(DELEGATED, preflight_hook=False)), self.PROMPT))
        for config, prompt in cases:
            with self.subTest(config=config, prompt=prompt):
                self.set_config(config)
                result = self.run_hook(self.payload(prompt))
                self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))

    def test_another_event_or_payload_shape_is_silent(self):
        # Grok Build also runs .claude/settings.json hooks, with a camelCase payload.
        self.set_config(json.dumps(DELEGATED))
        grok = json.dumps({"hookEventName": "UserPromptSubmit", "prompt": self.PROMPT})
        for stdin in (self.payload(self.PROMPT, event="PreToolUse"), grok):
            with self.subTest(stdin=stdin):
                result = self.run_hook(stdin)
                self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))

    def test_a_malformed_config_or_payload_never_blocks_the_prompt(self):
        for config, stdin in (("{not json", self.payload(self.PROMPT)),
                              (json.dumps(DELEGATED), "{not json"),
                              (json.dumps(DELEGATED), "[]"),
                              (json.dumps(DELEGATED), ""),
                              (json.dumps(DELEGATED), "\udcff")):
            with self.subTest(config=config, stdin=stdin):
                self.set_config(config)
                result = subprocess.run(
                    [sys.executable, str(self.policy / "adapter_claude_prompt.py")],
                    input=stdin.encode("utf-8", "surrogateescape"), capture_output=True,
                    cwd=self.root, timeout=30, check=False)
                self.assertEqual((result.returncode, result.stdout, result.stderr),
                                 (0, b"", b""))

    def test_a_missing_or_broken_module_never_blocks_the_prompt(self):
        self.set_config(json.dumps(DELEGATED))
        for content in (None, "raise RuntimeError('boom')\n", "import sys\nsys.exit(2)\n"):
            with self.subTest(content=content):
                module = self.policy / "preflight.py"
                if content is None:
                    module.unlink(missing_ok=True)
                else:
                    module.write_text(content, encoding="utf-8")
                result = self.run_hook(self.payload(self.PROMPT))
                self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))

    def test_an_exception_in_the_module_never_blocks_the_prompt(self):
        import adapter_claude_prompt
        self.assertTrue(callable(adapter_claude_prompt.main))
        for error in (RuntimeError("boom"), SystemExit(2), KeyboardInterrupt()):
            with self.subTest(error=type(error).__name__), \
                    mock.patch.object(preflight, "context_line", side_effect=error), \
                    mock.patch("sys.stdin") as stdin, mock.patch("sys.stdout") as stdout:
                stdin.read.return_value = self.payload(self.PROMPT)
                self.assertEqual(adapter_claude_prompt.main(), 0)
                stdout.write.assert_not_called()


class WiringTest(unittest.TestCase):
    def test_claude_settings_run_the_adapter_on_user_prompt_submit(self):
        settings = json.loads((REPO_ROOT / ".claude" / "settings.json").read_text())
        entries = settings["hooks"]["UserPromptSubmit"]
        commands = [h["command"] for e in entries for h in e["hooks"]]
        self.assertEqual(commands, [
            'python3 "$CLAUDE_PROJECT_DIR/.agents/policy/adapter_claude_prompt.py"'])
        hook = entries[0]["hooks"][0]
        self.assertNotIn("onFailure", hook)  # a failure must never block the prompt
        self.assertLessEqual(hook["timeout"], 10)

    def test_each_other_runtime_adapter_states_it_has_no_prompt_hook(self):
        for name in ("adapter_agy.py", "adapter_grok.py", "adapter_neo.py"):
            with self.subTest(adapter=name):
                text = (POLICY_DIR / name).read_text(encoding="utf-8")
                self.assertTrue("Delivery preflight prompt hook (#716): not wired" in text, name)

    def test_the_claude_adapter_states_it_is_wired(self):
        text = (POLICY_DIR / "adapter_claude_prompt.py").read_text(encoding="utf-8")
        self.assertIn("Wired in .claude/settings.json (UserPromptSubmit)", text)

    def test_the_other_runtime_hook_files_register_no_prompt_event(self):
        # The hook files are each runtime's JSON and TOML files in the installer's runtime
        # table; a runtime the config leaves out (`runtimes`, #745) is skipped by name.
        listed = runtime_table.listed()
        for runtime in runtime_table.names():
            hook_files = [path for kind in ("template", "project")
                          for path in runtime_table.files(runtime, kind)
                          if path.endswith((".json", ".toml"))]
            if runtime == "claude" or not hook_files:
                continue
            with self.subTest(runtime=runtime):
                if runtime not in listed:
                    self.skipTest(f"{runtime} is not listed in .agents/config.json → runtimes")
                for path in hook_files:
                    text = (REPO_ROOT / path).read_text(encoding="utf-8")
                    self.assertNotIn("preflight", text, path)

    def test_the_switch_starts_true_in_the_template_config(self):
        config = json.loads((REPO_ROOT / ".agents" / "config.json").read_text())
        self.assertIs(config["preflight_hook"], True)


if __name__ == "__main__":
    unittest.main()
