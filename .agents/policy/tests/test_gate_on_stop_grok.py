"""The Claude-format stop hook when Grok Build runs it (#1122).

Grok Build runs a project's `.claude/settings.json` hooks beside its own, with its camelCase
keys (`hookEventName`, `sessionId`, `cwd`, `workspaceRoot`) and the snake_case aliases
(`hook_event_name`). It names a subagent in `subagentType`, not `agent_type` (Grok user
guide, Hooks chapter; issues #1120, #1121). The guide does not name `subagentId`; the live
capture of 2026-12-14 (fixtures/grok/subagent_payloads.json, #1387) shows it on both
SubagentStart and SubagentStop. The records of `gate_on_stop.py` then name the subagent from
those fields, so the stop gate's records and `scripts/agent_records.py` tell a Reviewer or
Implementer from the Lead.

The capture also fixes what the stop gate reads (#1387): a Stop whose `reason` is not
`end_turn` (the session-end fire) starts no gate, and a SubagentStop names the subagent's own
transcript in `transcriptPath`, never in Claude Code's `agent_transcript_path`.

Run: python3 -m unittest discover -s .agents/policy/tests -p 'test_gate_on_stop_grok.py' -v
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

POLICY_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(POLICY_DIR))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import session_records  # noqa: E402
from script_harness import run_script  # noqa: E402

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "grok"
SUBAGENT_FIXTURE = FIXTURES / "subagent_payloads.json"
CAPTURED_NAMES = ("spawn_subagent PreToolUse", "SubagentStart", "subagent PreToolUse",
                  "SubagentStop", "Stop end_turn", "Stop shutdown")


def capture():
    return json.loads(SUBAGENT_FIXTURE.read_text())


def captured(name, **changes):
    """A copy of the captured payload `name`, with `changes` set on it."""
    payload = dict(capture()["payloads"][name])
    payload.update(changes)
    return payload


class GrokSubagentRecordTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name) / "checkout"
        self.root.mkdir()
        subprocess.run(["git", "init", "-q"], cwd=self.root, check=True)
        (self.root / ".agents").mkdir()
        (self.root / ".agents" / "config.json").write_text(json.dumps({}))
        self.file = Path(self._tmp.name) / "records.jsonl"
        patcher = mock.patch.dict(os.environ, {session_records.ENV_FILE: str(self.file)})
        patcher.start()
        self.addCleanup(patcher.stop)

    def grok(self, event, alias, **extra):
        payload = {"hookEventName": event, "hook_event_name": alias,
                   "sessionId": "grok-session-9", "cwd": str(self.root),
                   "workspaceRoot": str(self.root)}
        payload.update(extra)
        return payload

    def hook(self, payload):
        env = {k: v for k, v in os.environ.items() if k != "CLAUDE_PROJECT_DIR"}
        return run_script(POLICY_DIR / "gate_on_stop.py", input=json.dumps(payload),
                          cwd=self.root, env=env)

    def records(self):
        if not self.file.exists():
            return []
        return [json.loads(line) for line in self.file.read_text().splitlines()]

    def test_a_grok_subagent_start_and_stop_name_the_subagent(self):
        for event, alias in (("subagent_start", "SubagentStart"),
                             ("subagent_stop", "SubagentStop")):
            with self.subTest(event=alias):
                result = self.hook(self.grok(event, alias, subagentType="reviewer",
                                             subagentId="sub-4"))
                self.assertEqual(result.returncode, 0, result.stderr)
        start, stop = self.records()
        for record, event in ((start, "start"), (stop, "stop")):
            self.assertEqual((record["event"], record["agent_type"], record["agent_id"],
                              record["runtime"]),
                             (event, "reviewer", "sub-4", "grok"))
        self.assertEqual(stop["outcome"], "stopped")

    def test_a_grok_subagent_without_a_subagent_id_has_no_agent_id(self):
        # #1221 (ticket #1173, AC4): the session's subagents share the `sessionId`, so the
        # record keeps the role and a null agent id instead of joining them under it.
        result = self.hook(self.grok("subagent_stop", "SubagentStop",
                                     subagentType="implementer"))
        self.assertEqual(result.returncode, 0, result.stderr)
        [record] = self.records()
        self.assertEqual((record["agent_type"], record["agent_id"], record["runtime"]),
                         ("implementer", None, "grok"))

    def test_the_older_grok_event_value_is_named_the_same_way(self):
        result = self.hook(self.grok("SubagentStart", "SubagentStart",
                                     subagentType="reviewer", subagentId="sub-5"))
        self.assertEqual(result.returncode, 0, result.stderr)
        [record] = self.records()
        self.assertEqual((record["agent_type"], record["agent_id"]), ("reviewer", "sub-5"))

    def test_a_claude_code_subagent_is_recorded_as_before(self):
        for event in ("SubagentStart", "SubagentStop"):
            result = self.hook({"hook_event_name": event, "cwd": str(self.root),
                                "agent_type": "reviewer", "agent_id": "a7"})
            self.assertEqual(result.returncode, 0, result.stderr)
        start, stop = self.records()
        for record in (start, stop):
            self.assertEqual((record["agent_type"], record["agent_id"], record["runtime"]),
                             ("reviewer", "a7", "claude"))


class GrokCapturedSubagentPayloadTest(unittest.TestCase):
    """AC2 (#1387): the live SubagentStart, SubagentStop, and Stop payloads are fixtures, with
    the CLI version and the capture method, redacted as payloads.json is."""

    def test_the_fixture_names_the_cli_version_and_each_payload(self):
        data = capture()
        self.assertTrue(data["grok_cli_version"].startswith("grok 2.0.15"), data)
        self.assertEqual(data["captured_on"], "2026-12-14")
        self.assertEqual(data["workspace"], "/workspace/repo")
        self.assertEqual(tuple(data["payloads"]), CAPTURED_NAMES)

    def test_the_readme_names_the_version_the_method_and_the_isolation_gap(self):
        readme = (FIXTURES / "README.md").read_text()
        self.assertIn("subagent_payloads.json", readme)
        self.assertIn("grok 2.0.15 (f5c6f2a85b5a, public 1.0.106)", readme)
        self.assertIn("--trust --always-approve", readme)
        self.assertIn(".grok/agents/scribe.md", readme)
        self.assertIn("isolation", readme)

    def test_the_payloads_are_redacted_to_the_scratch_workspace_and_home(self):
        def strings(value):
            if isinstance(value, dict):
                for item in value.values():
                    yield from strings(item)
            elif isinstance(value, list):
                for item in value:
                    yield from strings(item)
            elif isinstance(value, str):
                yield value

        for name, payload in capture()["payloads"].items():
            with self.subTest(payload=name):
                self.assertEqual((payload["cwd"], payload["workspaceRoot"]),
                                 ("/workspace/repo", "/workspace/repo"))
                for text in strings(payload):
                    if text.startswith("/"):
                        self.assertTrue(text.startswith(("/workspace/repo",
                                                         "/home/user/.grok/")), text)

    def test_the_capture_shows_the_fields_the_stop_gate_reads(self):
        start, stop = captured("SubagentStart"), captured("SubagentStop")
        inside = captured("subagent PreToolUse")
        # SubagentStart fires in the parent, SubagentStop in the subagent's own session.
        self.assertNotEqual(start["sessionId"], start["subagentId"])
        self.assertEqual(stop["sessionId"], stop["subagentId"])
        self.assertEqual(start["subagentId"], stop["subagentId"])
        self.assertEqual(inside["sessionId"], stop["subagentId"])
        self.assertNotIn("subagentId", inside)
        self.assertEqual((start["subagentType"], stop["subagentType"]), ("scribe", "scribe"))
        # The subagent's own transcript at its stop; the parent's at its start.
        sub = stop["subagentId"]
        self.assertIn(f"/subagents/{sub}/{sub}.jsonl", stop["transcriptPath"])
        self.assertTrue(start["transcriptPath"].endswith(f"/{start['sessionId']}.jsonl"))
        self.assertEqual(stop["transcriptPath"], stop["transcript_path"])
        self.assertEqual((stop["phase"], stop["stopHookActive"]), ("gate", False))
        for name, payload in capture()["payloads"].items():
            self.assertNotIn("agent_transcript_path", payload, name)
        reasons = (captured("Stop end_turn")["reason"], captured("Stop shutdown")["reason"])
        self.assertEqual(reasons, ("end_turn", "shutdown"))


class GrokCaptureCase(unittest.TestCase):
    """A git checkout with a config, a transcript and a marker outside it, and the records in a
    temp file; captured payloads are fed with `cwd` set to the checkout."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        base = Path(self._tmp.name).resolve()
        self.root = base / "checkout"
        self.root.mkdir()
        subprocess.run(["git", "init", "-q"], cwd=self.root, check=True)
        (self.root / ".agents").mkdir()
        self.config({})
        self.transcript = base / "subagent.jsonl"
        self.marker = base / "gate-ran"
        self.file = base / "records.jsonl"
        patcher = mock.patch.dict(os.environ, {session_records.ENV_FILE: str(self.file)})
        patcher.start()
        self.addCleanup(patcher.stop)

    def config(self, values):
        (self.root / ".agents" / "config.json").write_text(json.dumps(values))

    def hook(self, payload):
        env = {k: v for k, v in os.environ.items() if k != "CLAUDE_PROJECT_DIR"}
        return run_script(POLICY_DIR / "gate_on_stop.py", input=json.dumps(payload),
                          cwd=self.root, env=env)

    def at_root(self, name, **changes):
        return captured(name, cwd=str(self.root), workspaceRoot=str(self.root), **changes)

    def own_transcript(self, name="SubagentStop", **changes):
        """The captured payload with its transcript keys naming the test's transcript."""
        return self.at_root(name, transcriptPath=str(self.transcript),
                            transcript_path=str(self.transcript), **changes)

    def records(self, kind=None):
        if not self.file.exists():
            return []
        found = [json.loads(line) for line in self.file.read_text().splitlines()]
        return [r for r in found if kind is None or r["record"] == kind]


class GrokStopReasonTest(GrokCaptureCase):
    """AC1 (#1387): only a Stop of a completed turn (`reason: end_turn`) is gated; the
    session-end fire (`shutdown`, `channel_closed`), whose answer Grok ignores and which it
    gives at most 1.5 s, starts no gate (G/10-hooks.md:634)."""

    def setUp(self):
        super().setUp()
        # The untracked config makes the tree dirty, so a gated stop runs test_command.
        self.config({"test_command": f"touch '{self.marker}' && exit 3"})

    def test_a_session_end_stop_exits_0_without_starting_a_gate(self):
        for reason in ("shutdown", "channel_closed"):
            with self.subTest(reason=reason):
                result = self.hook(self.at_root("Stop shutdown", reason=reason))
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stderr, "")
                self.assertFalse(self.marker.exists())

    def test_a_stop_without_end_turn_is_not_gated_either(self):
        payload = self.at_root("Stop shutdown")
        del payload["reason"]
        result = self.hook(payload)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.marker.exists())

    def test_an_end_turn_stop_is_gated_as_before(self):
        result = self.hook(self.at_root("Stop end_turn"))
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("Stop gate: `test_command`", result.stderr)
        self.assertTrue(self.marker.exists())

    def test_a_claude_code_stop_without_a_reason_is_gated_as_before(self):
        result = self.hook({"hook_event_name": "Stop", "cwd": str(self.root)})
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertTrue(self.marker.exists())


class GrokSubagentFieldsTest(GrokCaptureCase):
    """AC3 (#1387): the subagent's id, type, checkout, and transcript are read from the fields
    the capture shows: `subagentId`, `subagentType`, `cwd`, and the SubagentStop's
    `transcriptPath`; `agent_transcript_path`, which no Grok payload carries, is not read."""

    def test_the_start_and_stop_records_read_the_captured_fields(self):
        start = self.hook(self.at_root("SubagentStart"))
        self.assertEqual(start.returncode, 0, start.stderr)
        stop = self.hook(self.own_transcript())
        self.assertEqual(stop.returncode, 0, stop.stderr)
        sub = captured("SubagentStop")["subagentId"]
        first, last = self.records("session")
        for record, event in ((first, "start"), (last, "stop")):
            self.assertEqual((record["event"], record["agent_type"], record["agent_id"],
                              record["runtime"]), (event, "scribe", sub, "grok"))
        self.assertEqual((last["transcript"], last["worktree"]),
                         (str(self.transcript), str(self.root)))

    def test_the_camel_case_key_is_read_when_the_alias_is_missing(self):
        payload = self.own_transcript()
        del payload["transcript_path"]
        self.hook(payload)
        [record] = self.records("session")
        self.assertEqual(record["transcript"], str(self.transcript))

    def test_agent_transcript_path_is_not_read_from_a_grok_payload(self):
        payload = self.at_root("SubagentStop", agent_transcript_path=str(self.transcript))
        del payload["transcriptPath"], payload["transcript_path"]
        self.hook(payload)
        [record] = self.records("session")
        self.assertIsNone(record["transcript"])

    def test_a_grok_main_session_stop_is_not_recorded(self):
        self.hook(self.at_root("Stop end_turn", transcriptPath=str(self.transcript)))
        self.assertEqual(self.records(), [])


def grok_transcript_rows(command, path, reason="Agents may not change hook files."):
    """A denied shell command, then a file-tool write to `path`, in the rows the deny-redo check
    reads (Claude Code's tool_use and tool_result blocks): the capture records no Grok
    transcript rows, only their file (see the README)."""
    use = {"type": "assistant", "message": {"role": "assistant", "content": [
        {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": command}}]}}
    deny = {"type": "user", "message": {"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": "t1", "is_error": True,
         "content": f"Blocked by repository policy: {reason}"}]}}
    write = {"type": "assistant", "message": {"role": "assistant", "content": [
        {"type": "tool_use", "id": "t2", "name": "Write",
         "input": {"file_path": path, "content": "{}"}}]}}
    done = {"type": "user", "message": {"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": "t2", "content": "written"}]}}
    return [use, deny, write, done]


class GrokDenyRedoTest(GrokCaptureCase):
    """AC4 (#1387): at a Grok SubagentStop the deny-redo check runs on the transcript its
    `transcriptPath` names, the subagent's own."""

    TARGET = ".grok/hooks/policy.json"

    def setUp(self):
        super().setUp()
        command = f"printf '{{}}' > {self.TARGET}"
        rows = grok_transcript_rows(command, str(self.root / self.TARGET))
        self.transcript.write_text("".join(json.dumps(row) + "\n" for row in rows))
        self.command = command

    def test_a_write_after_a_deny_blocks_the_grok_subagent_stop_once(self):
        result = self.hook(self.own_transcript())
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("Deny redo:", result.stderr)
        self.assertIn(self.command, result.stderr)
        [redo] = self.records("deny_redo")
        self.assertEqual((redo["agent_type"], redo["runtime"], redo["transcript"]),
                         ("scribe", "grok", str(self.transcript)))
        again = self.hook(self.own_transcript(stopHookActive=True, stop_hook_active=True))
        self.assertEqual(again.returncode, 0, again.stderr)

    def test_the_parents_transcript_of_a_subagent_start_is_never_checked(self):
        result = self.hook(self.own_transcript("SubagentStart"))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.records("deny_redo"), [])


if __name__ == "__main__":
    unittest.main()
