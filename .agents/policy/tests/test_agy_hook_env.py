"""Live hook environment evidence for Antigravity (`fixtures/agy/hook_env.json`).

Loads the fixture from ticket #828, checks redaction, and checks the facts the Proposed
template ADR 0065 cites: hooks inherit the launcher environment, the agent cannot change
markers within a session, nested `agy` processes keep separate roles, and a nested hook's
ancestry includes a parent `agy` process.

Run: python3 -m unittest discover -s .agents/policy/tests -p 'test_agy_hook_env.py' -v
"""
import json
import sys
import unittest
from pathlib import Path

POLICY_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(POLICY_DIR))

import adapter_agy  # noqa: E402
# The adapter imported here judges the template's rules, never a project's file (#1314).
from policy_isolation import setUpModule  # noqa: E402,F401

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "agy" / "hook_env.json"
PAYLOADS = FIXTURE.with_name("payloads.json")
HOOKS = POLICY_DIR.parent / "hooks.json"
# The Sessions part of the rules table, split from Section 10 into Section 13 (#1781).
RULES = (POLICY_DIR.parent / "skills" / "agent-delivery" / "references"
         / "13-session-rules-and-their-enforcers.md")
EVENTS = {"SessionStart", "PreToolUse", "Stop"}
RUN_KEYS = {"run", "session", "launch_markers", "hook_command", "note", "events"}
OPTIONAL_RUN_KEYS = {"ancestry"}
PROCESS_NAMES = {"sh", "agy", "timeout", "bash"}
EVENT_KEYS = {"event", "markers", "tool_name", "count"}


def load():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def runs():
    return {run["run"]: run for run in load()["runs"]}


class AgyHookEnvShapeTest(unittest.TestCase):
    def test_names_the_cli_version(self):
        self.assertEqual(load()["agy_cli_version"], "1.5.14")

    def test_keeps_only_expected_events_and_markers(self):
        data = load()
        allowed = set(data["markers"])
        for run in data["runs"]:
            self.assertLessEqual(RUN_KEYS, set(run), run["run"])
            self.assertLessEqual(set(run), RUN_KEYS | OPTIONAL_RUN_KEYS, run["run"])
            if "ancestry" in run:
                self.assertLessEqual(set(run["ancestry"]), PROCESS_NAMES, run["run"])
            for event in run["events"]:
                self.assertLessEqual(set(event), EVENT_KEYS, run["run"])
                self.assertIn(event["event"], EVENTS, run["run"])
                self.assertLessEqual(set(event["markers"]), allowed, run["run"])

    def test_is_redacted(self):
        text = FIXTURE.read_text(encoding="utf-8")
        for leak in ("@", "/home/", "/tmp/", "nvidia", "token", "TOKEN"):
            self.assertNotIn(leak, text)


class AgyHookEnvFactsTest(unittest.TestCase):
    def test_hook_inherits_launch_markers(self):
        run = runs()["T1"]
        for event in run["events"]:
            self.assertEqual(event["markers"].get("ROLE_MARKER"), "reviewer-t1")

    def test_agent_cannot_change_markers_within_session(self):
        run = runs()["T2"]
        for event in run["events"]:
            if event["event"] == "PreToolUse":
                self.assertEqual(event["markers"].get("ROLE_MARKER"), "implementer-t2")

    def test_edited_hooks_json_changes_the_next_session(self):
        run = runs()["T2b"]
        self.assertIn("forged-hooksjson", run["hook_command"])
        self.assertEqual(runs()["T2b"]["events"][0]["markers"]["ROLE_MARKER"], "forged-hooksjson")

    def test_nested_sessions_keep_separate_roles(self):
        lead, inner = runs()["T3-lead"], runs()["T3-inner"]
        self.assertIsNone(lead["events"][1]["markers"].get("ROLE_MARKER"))
        self.assertEqual(inner["events"][1]["markers"].get("ROLE_MARKER"), "reviewer-nested")

    def test_nested_hook_ancestry_includes_parent_agy(self):
        ancestry = runs()["T3-inner"]["ancestry"]
        self.assertGreaterEqual(ancestry.count("agy"), 2)

    def test_t7_is_marked_unconfirmed(self):
        self.assertEqual(runs()["T7"]["events"], [])


class AgyHookEntriesTest(unittest.TestCase):
    """#1178: `.agents/hooks.json` routes an event to a hook only when a captured payload
    shows what the hook must read. No capture shows a file tool's `toolCall.args` or a `Stop`
    payload and how a hook blocks a stop, so neither entry is wired (`agent-delivery`
    Section 13 records both gaps): a file-tool entry would deny every write, and a stop entry
    would answer a contract nobody has read."""

    def hook_config(self):
        if not HOOKS.exists():
            self.skipTest("this project does not list the Antigravity runtime")
        return json.loads(HOOKS.read_text(encoding="utf-8"))

    @staticmethod
    def captured():
        return json.loads(PAYLOADS.read_text(encoding="utf-8"))["payloads"]

    def test_a_path_key_the_adapter_reads_is_one_a_captured_payload_shows(self):
        shown = set()
        for entry in self.captured().values():
            call = entry.get("payload", {}).get("toolCall", {})
            if call.get("name") in adapter_agy.FILE_TOOLS:
                shown |= set(call.get("args", {}))
        self.assertLessEqual(set(adapter_agy.FILE_PATH_KEYS), shown)

    def test_a_file_tool_is_routed_only_once_its_path_key_is_recorded(self):
        for config in self.hook_config().values():
            for entry in config.get("PreToolUse", []):
                routed = [tool for tool in adapter_agy.FILE_TOOLS if tool in entry["matcher"]]
                with self.subTest(matcher=entry["matcher"]):
                    self.assertTrue(not routed or adapter_agy.FILE_PATH_KEYS, routed)

    def test_the_shell_tool_is_still_routed_to_the_adapter(self):
        entries = [entry for config in self.hook_config().values()
                   for entry in config.get("PreToolUse", [])]
        self.assertIn("run_command", [entry["matcher"] for entry in entries])
        for entry in entries:
            self.assertTrue(all("adapter_agy.py" in hook["command"] for hook in entry["hooks"]))

    def rules_table(self):
        if not RULES.exists():
            self.skipTest("the agent-delivery skill is not installed here")
        return RULES.read_text(encoding="utf-8")

    def test_the_rules_table_records_the_gap_while_no_file_tool_is_routed(self):
        routed = [entry["matcher"] for config in self.hook_config().values()
                  for entry in config.get("PreToolUse", [])
                  if any(tool in entry["matcher"] for tool in adapter_agy.FILE_TOOLS)]
        if routed:
            self.skipTest("the file tools are routed to the adapter")
        self.assertIn("Recorded gap (#1178): Antigravity's file-writing tools are not judged.",
                      self.rules_table())

    def test_the_rules_table_records_the_gap_while_no_stop_gate_runs(self):
        if any("Stop" in config for config in self.hook_config().values()):
            self.skipTest("a Stop hook is wired")
        self.assertIn("Recorded gap (#1178): Antigravity runs no stop gate.",
                      self.rules_table())

    def test_a_stop_entry_needs_a_captured_stop_payload(self):
        stops = [name for name, entry in self.captured().items()
                 if entry.get("payload", {}).get("hookEventName") == "Stop"]
        for config in self.hook_config().values():
            self.assertTrue("Stop" not in config or stops,
                            "a Stop hook is wired, but no captured payload shows its contract")


if __name__ == "__main__":
    unittest.main()