"""Tests for the turn-budget warning hook (#952, #936 item 1).

turn_budget.py is Claude Code's PostToolUse hook for subagents: it counts the subagent's
assistant turns in its transcript and, at the `turn_warnings` fractions of its `maxTurns`, adds
`additionalContext` telling it to commit and push green work; each warning is a `turn_warning`
record through session_records.py.

Run: python3 -m unittest discover -s .agents/policy/tests -p 'test_turn_budget.py'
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
REPO_ROOT = POLICY_DIR.parents[1]
sys.path.insert(0, str(POLICY_DIR))

import runtime_table  # noqa: E402
import session_records  # noqa: E402
import turn_budget  # noqa: E402

# git for a scratch checkout: no signing, and no detached `gc` or `maintenance` that could
# write into `.git` while the test removes it (script_harness.QUIET_GIT, as options).
GIT = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false",
       "-c", "maintenance.auto=false", "-c", "gc.auto=0"]

AGENT_ID = "a0123456789abcdef"
SESSION = "5ec9f3ef-0000-4000-8000-000000000000"


def transcript_rows(turns, tools_last=1):
    """Rows of a subagent transcript with `turns` assistant messages, each split into one row
    per content block as Claude Code writes them; the last has `tools_last` tool calls."""
    rows = [{"type": "user", "message": {"role": "user", "content": "brief"}}]
    for n in range(1, turns + 1):
        count = tools_last if n == turns else 1
        rows.append({"type": "assistant", "isSidechain": True, "agentId": AGENT_ID,
                     "message": {"id": f"msg_{n}", "role": "assistant",
                                 "content": [{"type": "text", "text": "thinking aloud"}]}})
        for k in range(count):
            rows.append({"type": "assistant", "isSidechain": True, "agentId": AGENT_ID,
                         "message": {"id": f"msg_{n}", "role": "assistant", "content": [
                             {"type": "tool_use", "id": f"toolu_{n}_{k}", "name": "Bash",
                              "input": {}}]}})
            rows.append({"type": "user", "message": {"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": f"toolu_{n}_{k}"}]}})
    return rows


class ProjectCase(unittest.TestCase):
    """A project with an implementer of maxTurns 200 and a session holding its transcript."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp))
        self.root = self.tmp / "project"
        (self.root / ".claude" / "agents").mkdir(parents=True)
        (self.root / ".agents").mkdir()
        self.agent("implementer", 200)
        self.sessions = self.tmp / "sessions"
        self.main_transcript = self.sessions / f"{SESSION}.jsonl"
        self.subagents = self.sessions / SESSION / "subagents"
        self.subagents.mkdir(parents=True)
        self.main_transcript.write_text("")
        self.records_file = self.tmp / "records.jsonl"
        self.state = self.tmp / "state"
        patcher = mock.patch.dict(os.environ, {session_records.ENV_FILE: str(self.records_file),
                                               turn_budget.STATE_ENV: str(self.state)})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.config({})

    def agent(self, name, max_turns):
        lines = ["---", f"name: {name}", "description: an agent", "isolation: worktree"]
        if max_turns is not None:
            lines.append(f"maxTurns: {max_turns}")
        text = "\n".join(lines + ["---", "", "You are an agent.", "maxTurns: 1", ""])
        (self.root / ".claude" / "agents" / f"{name}.md").write_text(text)

    def config(self, config):
        (self.root / ".agents" / "config.json").write_text(json.dumps(config))

    def write_transcript(self, turns, tools_last=1):
        path = self.subagents / f"agent-{AGENT_ID}.jsonl"
        path.write_text("".join(json.dumps(row) + "\n"
                                for row in transcript_rows(turns, tools_last)))
        return path

    def write_partial(self, turns, turn):
        """`turns` whole messages, then only the text row of message `turn` (no tool call yet)."""
        path = self.write_transcript(turns)
        with path.open("a") as handle:
            handle.write(json.dumps({"type": "assistant", "agentId": AGENT_ID, "message": {
                "id": f"msg_{turn}", "role": "assistant",
                "content": [{"type": "text", "text": "about to call"}]}}) + "\n")
        return path

    def payload(self, turns, tool=0, **extra):
        payload = {"hook_event_name": "PostToolUse", "session_id": SESSION,
                   "transcript_path": str(self.main_transcript), "cwd": str(self.tmp),
                   "agent_id": AGENT_ID, "agent_type": "implementer", "tool_name": "Bash",
                   "tool_input": {}, "tool_use_id": f"toolu_{turns}_{tool}"}
        payload.update(extra)
        return payload

    def answer(self, payload):
        return turn_budget.answer(payload, self.root)

    def records(self):
        if not self.records_file.exists():
            return []
        return [json.loads(line) for line in self.records_file.read_text().splitlines()]


class WarningTest(ProjectCase):
    def test_turn_150_of_200_gets_the_reminder(self):
        self.write_transcript(150)
        answer = self.answer(self.payload(150))
        output = answer["hookSpecificOutput"]
        self.assertEqual(output["hookEventName"], "PostToolUse")
        line = output["additionalContext"]
        self.assertIn("turn 150 of 200", line)
        self.assertIn("commit and push", line)
        self.assertIn("report what remains", line)

    def test_each_default_fraction_warns_and_no_other_turn_does(self):
        warned = []
        for turn in range(1, 201):
            self.write_transcript(turn)
            if self.answer(self.payload(turn)) is not None:
                warned.append(turn)
        self.assertEqual(warned, [100, 150, 180])

    def test_each_warning_is_a_turn_warning_record(self):
        for turn in (99, 100, 150):
            self.write_transcript(turn)
            self.answer(self.payload(turn))
        records = self.records()
        self.assertEqual([(r["record"], r["agent_id"], r["turn"], r["max_turns"])
                          for r in records],
                         [("turn_warning", AGENT_ID, 100, 200),
                          ("turn_warning", AGENT_ID, 150, 200)])
        self.assertEqual(records[0]["agent_type"], "implementer")

    def test_parallel_tool_calls_of_one_turn_warn_once(self):
        self.write_transcript(150, tools_last=3)
        answers = [self.answer(self.payload(150, tool)) for tool in range(3)]
        self.assertIsNotNone(answers[0])
        self.assertEqual(answers[1:], [None, None])
        self.assertEqual(len(self.records()), 1)

    def test_configured_fractions_apply(self):
        self.config({"turn_warnings": [0.25]})
        self.write_transcript(50)
        self.assertIsNotNone(self.answer(self.payload(50)))
        self.write_transcript(100)
        self.assertIsNone(self.answer(self.payload(100)))

    def test_a_fraction_rounds_up_to_a_whole_turn(self):
        self.agent("implementer", 7)
        self.config({"turn_warnings": [0.5]})
        self.write_transcript(4)
        line = self.answer(self.payload(4))["hookSpecificOutput"]["additionalContext"]
        self.assertIn("turn 4 of 7", line)

    def test_the_subagent_transcript_path_itself_is_read(self):
        path = self.write_transcript(100)
        self.assertIsNotNone(self.answer(self.payload(100, transcript_path=str(path))))


class OffTest(ProjectCase):
    def test_turn_warnings_false_adds_nothing_and_records_nothing(self):
        self.config({"turn_warnings": False})
        self.write_transcript(150)
        self.assertIsNone(self.answer(self.payload(150)))
        self.assertEqual(self.records(), [])

    def test_a_missing_key_takes_the_default(self):
        self.config({"delivery_mode": "delegated"})
        self.assertEqual(turn_budget.fractions({}), (0.5, 0.75, 0.9))
        self.write_transcript(180)
        self.assertIsNotNone(self.answer(self.payload(180)))

    def test_true_takes_the_default(self):
        self.assertEqual(turn_budget.fractions({"turn_warnings": True}), (0.5, 0.75, 0.9))

    def test_an_invalid_value_turns_it_off(self):
        for value in ([], [0], [1], [1.5], [-0.5], ["0.5"], [True], 0.5, "yes", None, {}):
            with self.subTest(value=value):
                self.assertEqual(turn_budget.fractions({"turn_warnings": value}), ())

    def test_records_off_still_warns(self):
        self.config({"agent_records": False})
        self.write_transcript(150)
        self.assertIsNotNone(self.answer(self.payload(150)))
        self.assertEqual(self.records(), [])


class NoGuessTest(ProjectCase):
    """Without the agent's identity, its transcript, or its maxTurns, nothing is added."""

    def setUp(self):
        super().setUp()
        self.write_transcript(150)

    def test_the_main_session_gets_nothing(self):
        payload = self.payload(150)
        del payload["agent_id"]
        self.assertIsNone(self.answer(payload))

    def test_another_event_gets_nothing(self):
        for event in ("PreToolUse", "postToolUse", None):
            with self.subTest(event=event):
                self.assertIsNone(self.answer(self.payload(150, hook_event_name=event)))

    def test_an_agent_without_max_turns_gets_nothing(self):
        self.agent("implementer", None)
        self.assertIsNone(self.answer(self.payload(150)))

    def test_an_unknown_agent_type_gets_nothing(self):
        self.assertIsNone(self.answer(self.payload(150, agent_type="general-purpose")))

    def test_unsafe_names_are_never_used_as_paths(self):
        for field, value in (("agent_id", "../a"), ("agent_type", "../implementer"),
                             ("agent_type", "plugin:implementer"), ("agent_id", "")):
            with self.subTest(field=field, value=value):
                self.assertIsNone(self.answer(self.payload(150, **{field: value})))

    def test_a_missing_transcript_gets_nothing(self):
        (self.subagents / f"agent-{AGENT_ID}.jsonl").unlink()
        self.assertIsNone(self.answer(self.payload(150)))

    def test_a_tool_call_below_every_warning_turn_gets_nothing(self):
        self.write_transcript(99)
        self.assertIsNone(self.answer(self.payload(98)))
        self.assertIsNone(self.answer(self.payload(99)))

    def test_api_error_rows_and_broken_lines_are_not_turns(self):
        path = self.write_transcript(99)
        with path.open("a") as handle:
            handle.write("{not json\n")
            handle.write(json.dumps({"type": "assistant", "isApiErrorMessage": True,
                                     "message": {"id": "err", "content": []}}) + "\n")
        self.assertIsNone(self.answer(self.payload(99)))


class LateTranscriptTest(ProjectCase):
    """The current message may reach the transcript after the PostToolUse hook runs (#1030)."""

    def test_a_call_whose_message_is_not_written_yet_is_the_next_turn(self):
        self.write_transcript(99)
        line = self.answer(self.payload(100))["hookSpecificOutput"]["additionalContext"]
        self.assertIn("turn 100 of 200", line)

    def test_a_partly_written_message_is_not_counted_twice(self):
        self.write_partial(98, 99)
        self.assertIsNone(self.answer(self.payload(99)))
        self.write_partial(99, 100)
        line = self.answer(self.payload(100))["hookSpecificOutput"]["additionalContext"]
        self.assertIn("turn 100 of 200", line)

    def test_a_later_call_on_the_warned_turn_warns_no_more(self):
        self.write_transcript(99)
        self.assertIsNotNone(self.answer(self.payload(100)))
        self.write_transcript(100, tools_last=2)
        self.assertIsNone(self.answer(self.payload(100, 1)))
        self.assertEqual(len(self.records()), 1)

    def test_a_skipped_warning_turn_warns_at_the_next_call(self):
        self.write_transcript(90)
        self.assertIsNone(self.answer(self.payload(90)))
        self.write_transcript(120)
        line = self.answer(self.payload(120))["hookSpecificOutput"]["additionalContext"]
        self.assertIn("turn 120 of 200", line)
        self.write_transcript(121)
        self.assertIsNone(self.answer(self.payload(121)))

    def test_passing_two_warning_turns_at_once_warns_once(self):
        self.write_transcript(160)
        self.assertIsNotNone(self.answer(self.payload(160)))
        self.write_transcript(170)
        self.assertIsNone(self.answer(self.payload(170)))
        self.write_transcript(180)
        self.assertIsNotNone(self.answer(self.payload(180)))
        self.assertEqual([r["turn"] for r in self.records()], [160, 180])

    def test_each_fraction_warns_exactly_once_across_many_calls(self):
        warned = []
        for turn in range(1, 201):
            for tool in range(3):
                if tool == 0 and turn % 2:
                    self.write_transcript(turn - 1)
                else:
                    self.write_transcript(turn, tools_last=3)
                if self.answer(self.payload(turn, tool)) is not None:
                    warned.append(turn)
        self.assertEqual(warned, [100, 150, 180])
        self.assertEqual([r["turn"] for r in self.records()], [100, 150, 180])

    def test_each_agent_has_its_own_warnings(self):
        self.write_transcript(100)
        self.assertIsNotNone(self.answer(self.payload(100)))
        other = "b0123456789abcdef"
        path = self.subagents / f"agent-{other}.jsonl"
        path.write_text((self.subagents / f"agent-{AGENT_ID}.jsonl").read_text())
        self.assertIsNotNone(self.answer(self.payload(100, agent_id=other)))


class StateTest(ProjectCase):
    """The warnings already given live in per-agent markers; without them, nothing is added."""

    def test_a_warning_leaves_a_marker_for_the_agent(self):
        self.write_transcript(100)
        self.answer(self.payload(100))
        self.assertTrue((self.state / f"{AGENT_ID}-100").is_file())

    def test_a_state_dir_under_a_symlink_warns_at_the_configured_fractions(self):
        """A TURN_BUDGET_STATE_DIR under a symlinked directory still warns (#1037)."""
        real = self.tmp / "private"
        real.mkdir()
        linked = self.tmp / "tmp-link"
        linked.symlink_to(real)
        state = linked / "turn_budget"
        self.agent("implementer", 10)
        self.config({"turn_warnings": [0.5, 0.9]})
        with mock.patch.dict(os.environ, {turn_budget.STATE_ENV: str(state)}):
            self.assertEqual(turn_budget.state_dir(self.root), (real / "turn_budget").resolve())
            warned = []
            for turn in range(1, 11):
                self.write_transcript(turn)
                answer = self.answer(self.payload(turn))
                if answer is not None:
                    warned.append(turn)
                    line = answer["hookSpecificOutput"]["additionalContext"]
                    self.assertIn(f"turn {turn} of 10", line)
        self.assertEqual(warned, [5, 9])
        self.assertTrue((real / "turn_budget" / f"{AGENT_ID}-5").is_file())
        self.assertTrue((real / "turn_budget" / f"{AGENT_ID}-9").is_file())

    def test_a_relative_state_dir_resolves_against_the_working_directory(self):
        """The janitor shares this resolver, so both name one directory (#1156 AC2)."""
        here = os.getcwd()
        os.chdir(self.tmp)
        try:
            with mock.patch.dict(os.environ, {turn_budget.STATE_ENV: "relative-markers"}):
                directory = turn_budget.state_dir(self.root)
        finally:
            os.chdir(here)
        self.assertTrue(directory.is_absolute())
        self.assertEqual(directory, (self.tmp / "relative-markers").resolve())

    def test_unusable_state_gives_no_warning_and_never_raises(self):
        blocker = self.tmp / "blocker"
        blocker.write_text("")
        for state in (blocker / "state", blocker):
            with self.subTest(state=state), \
                    mock.patch.dict(os.environ, {turn_budget.STATE_ENV: str(state)}):
                for turn in (150, 151, 152):
                    self.write_transcript(turn)
                    self.assertIsNone(self.answer(self.payload(turn)))
        self.assertEqual(self.records(), [])

    def test_a_marker_link_is_never_followed(self):
        self.state.mkdir()
        target = self.tmp / "target"
        (self.state / f"{AGENT_ID}-100").symlink_to(target)
        self.write_transcript(100)
        self.assertIsNone(self.answer(self.payload(100)))
        self.assertFalse(target.exists())

    def test_without_a_checkout_or_state_dir_nothing_is_added(self):
        with mock.patch.dict(os.environ):
            del os.environ[turn_budget.STATE_ENV]
            self.write_transcript(150)
            self.assertIsNone(self.answer(self.payload(150)))

    def test_the_hook_is_silent_when_no_main_checkout_exists(self):
        with mock.patch.dict(os.environ):
            del os.environ[turn_budget.STATE_ENV]
            with mock.patch.object(session_records, "_main_checkout", return_value=None):
                self.assertIsNone(turn_budget.state_dir(self.tmp))
                self.write_transcript(150)
                self.assertIsNone(self.answer(self.payload(150)))
        self.assertEqual(self.records(), [])

    def test_the_default_state_dir_is_in_the_main_checkout(self):
        if session_records._main_checkout(REPO_ROOT) is None:
            self.skipTest("an installed project may not be a git checkout")
        with mock.patch.dict(os.environ):
            del os.environ[turn_budget.STATE_ENV]
            self.assertEqual(turn_budget.state_dir(REPO_ROOT),
                             session_records._main_checkout(REPO_ROOT)
                             / ".agents" / "state" / "turn_budget")

    def test_the_main_session_reads_nothing(self):
        payload = self.payload(150)
        del payload["agent_id"]
        with mock.patch.object(turn_budget, "load_config") as config, \
                mock.patch.object(turn_budget, "_read") as read:
            self.assertIsNone(self.answer(payload))
        config.assert_not_called()
        read.assert_not_called()
        self.assertFalse(self.state.exists())


class MainTest(unittest.TestCase):
    def run_main(self, stdin):
        written = []
        out = mock.MagicMock()
        out.write.side_effect = written.append
        with mock.patch.object(sys, "stdin", mock.MagicMock(read=lambda: stdin)), \
                mock.patch.object(sys, "stdout", out):
            code = turn_budget.main()
        return code, "".join(written)

    def test_broken_input_exits_0_with_no_output(self):
        for stdin in ("", "{", "[]", "null"):
            with self.subTest(stdin=stdin):
                self.assertEqual(self.run_main(stdin), (0, ""))

    def test_an_error_in_answer_exits_0_with_no_output(self):
        with mock.patch.object(turn_budget, "answer", side_effect=RuntimeError("boom")):
            self.assertEqual(self.run_main(json.dumps({"hook_event_name": "PostToolUse"})),
                             (0, ""))

    def test_a_warning_is_printed_as_json(self):
        answer = {"hookSpecificOutput": {"hookEventName": "PostToolUse",
                                         "additionalContext": "x"}}
        with mock.patch.object(turn_budget, "answer", return_value=answer):
            code, text = self.run_main(json.dumps({"hook_event_name": "PostToolUse"}))
        self.assertEqual((code, json.loads(text)), (0, answer))

    def test_the_answer_never_blocks(self):
        answer = turn_budget.warning(150, 200)
        self.assertNotIn("decision", answer)
        self.assertNotIn("continue", answer)


class TurnWarningRecordTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp))
        self.file = self.tmp / "records.jsonl"
        patcher = mock.patch.dict(os.environ, {session_records.ENV_FILE: str(self.file)})
        patcher.start()
        self.addCleanup(patcher.stop)

    def records(self):
        if not self.file.exists():
            return []
        return [json.loads(line) for line in self.file.read_text().splitlines()]

    def test_a_warning_is_recorded_with_the_agent_id_and_the_turn(self):
        written = session_records.record_turn_warning(
            str(self.tmp), {}, agent_type="implementer", agent_id="a1b2", turn=150,
            max_turns=200, runtime="claude")
        self.assertTrue(written)
        [record] = self.records()
        self.assertEqual(record["record"], "turn_warning")
        self.assertEqual((record["agent_id"], record["agent_type"]), ("a1b2", "implementer"))
        self.assertEqual((record["turn"], record["max_turns"]), (150, 200))
        self.assertEqual(record["runtime"], "claude")

    def test_records_off_writes_nothing(self):
        written = session_records.record_turn_warning(
            str(self.tmp), {"agent_records": False}, agent_type="implementer", agent_id="a1",
            turn=100, max_turns=200, runtime="claude")
        self.assertFalse(written)
        self.assertEqual(self.records(), [])

    def test_a_failing_write_returns_false_and_never_raises(self):
        with mock.patch.object(session_records, "_append", side_effect=OSError("disk")):
            self.assertFalse(session_records.record_turn_warning(
                str(self.tmp), {}, agent_type="implementer", agent_id="a1", turn=100,
                max_turns=200, runtime="claude"))


# Grok Build (#1220). The ids are those of the live capture of 2026-12-14
# (fixtures/grok/subagent_payloads.json): the parent session and its first subagent.
GROK_PARENT = "80f2d4bb-db04-41c0-a8f0-d026c1d7edee"
GROK_ID = "df38b032-42c4-43dc-a064-2641de2171c2"


def grok_call(n, k=0):
    """A tool call id in the form Grok wrote it in the capture (`call-<uuid>-<k>\\nfc_..._0`)."""
    return f"call-{n:08d}-0000-4000-8000-000000000000-{k}\nfc_{n:08d}_0"


def grok_rows(turns, tools_last=1):
    """Rows of a Grok subagent transcript with `turns` assistant messages, in the form of the
    transcript the capture of 2026-12-14 left beside its payloads (`<parent>/subagents/<id>/
    <id>.jsonl`): one row per message, `role` and `message.content` only, with no `type`, no
    message id, and no tool result rows; the last message has `tools_last` tool calls."""
    rows = [{"role": "user", "message": {"content": [{"type": "text", "text": "brief"}]}}]
    for n in range(1, turns + 1):
        count = tools_last if n == turns else 1
        content = [{"type": "text", "text": "thinking aloud"}]
        content += [{"type": "tool_use", "id": grok_call(n, k), "name": "Write", "input": {}}
                    for k in range(count)]
        rows.append({"role": "assistant", "message": {"content": content}})
    return rows


class GrokCase(ProjectCase):
    """A Grok Build subagent of type implementer in the same project (#1220).

    No PostToolUse payload of a Grok subagent is captured. Its shape comes from the Grok user
    guide (`~/.grok/docs/user-guide/10-hooks.md`, grok 2.0.15) and the captured PreToolUse of
    the subagent: "Every event carries the same common fields: `hookEventName`, `sessionId`,
    `cwd`, `workspaceRoot`, ..." (:462), with Claude's snake_case aliases `session_id`,
    `transcript_path`, `tool_name`, `tool_input`, `tool_response`, `tool_use_id` (:739), "the
    `PostToolUse` tool output is `toolResult`" (:740), and "Subagent identity is
    `subagentType`, not `agent_type`" (:757). The captured PreToolUse of the subagent carries
    its own id as `sessionId`, no `subagentId`, and its own transcript as `transcriptPath`."""

    def setUp(self):
        super().setUp()
        self.grok_dir = self.tmp / "agent-transcripts" / GROK_PARENT
        self.grok_transcript = self.grok_dir / "subagents" / GROK_ID / f"{GROK_ID}.jsonl"
        self.grok_transcript.parent.mkdir(parents=True)

    def write_grok(self, turns, tools_last=1):
        self.grok_transcript.write_text("".join(json.dumps(row) + "\n"
                                                for row in grok_rows(turns, tools_last)))
        return self.grok_transcript

    def grok_payload(self, turn, tool=0, **extra):
        transcript = str(self.grok_transcript)
        payload = {"hookEventName": "post_tool_use", "hook_event_name": "PostToolUse",
                   "sessionId": GROK_ID, "session_id": GROK_ID, "cwd": str(self.tmp),
                   "workspaceRoot": str(self.tmp), "permissionMode": "default",
                   "transcriptPath": transcript, "transcript_path": transcript,
                   "toolName": "write", "tool_name": "write", "toolInput": {}, "tool_input": {},
                   "toolUseId": grok_call(turn, tool), "tool_use_id": grok_call(turn, tool),
                   "toolResult": {}, "tool_response": {}, "toolInputTruncated": False,
                   "subagentType": "implementer"}
        payload.update(extra)
        return payload


class GrokWarningTest(GrokCase):
    def test_a_grok_subagent_at_turn_150_of_200_gets_the_same_reminder(self):
        # #1220 AC1: the warning a Claude Code subagent gets, from Grok's payload.
        self.write_grok(150)
        answer = self.answer(self.grok_payload(150))
        self.assertIsNotNone(answer)
        self.assertEqual(answer, turn_budget.warning(150, 200))

    def test_each_default_fraction_warns_a_grok_subagent_once(self):
        warned = []
        for turn in range(1, 201):
            self.write_grok(turn)
            if self.answer(self.grok_payload(turn)) is not None:
                warned.append(turn)
        self.assertEqual(warned, [100, 150, 180])

    def test_parallel_grok_calls_of_one_turn_warn_once(self):
        self.write_grok(150, tools_last=3)
        answers = [self.answer(self.grok_payload(150, tool)) for tool in range(3)]
        self.assertIsNotNone(answers[0])
        self.assertEqual(answers[1:], [None, None])

    def test_a_grok_call_not_in_the_transcript_yet_is_the_next_turn(self):
        # The capture does not show whether Grok writes the message before PostToolUse runs:
        # a call whose id is not written yet is on the turn after the last message (#1030).
        self.write_grok(149)
        line = self.answer(self.grok_payload(150))["hookSpecificOutput"]["additionalContext"]
        self.assertIn("turn 150 of 200", line)

    def test_the_grok_warning_is_recorded_with_the_runtime_and_the_subagent(self):
        self.write_grok(100)
        self.answer(self.grok_payload(100))
        [record] = self.records()
        self.assertEqual((record["record"], record["runtime"], record["agent_type"],
                          record["agent_id"], record["turn"], record["max_turns"]),
                         ("turn_warning", "grok", "implementer", GROK_ID, 100, 200))

    def test_the_hook_script_prints_the_grok_warning(self):
        # The script reads this checkout's own `.claude/agents/implementer.md` and config.
        budget = turn_budget.max_turns(REPO_ROOT, "implementer")
        wanted = turn_budget.fractions(turn_budget.load_config(REPO_ROOT))
        if budget is None or not wanted:
            self.skipTest("this checkout's implementer has no maxTurns or warns at no turn")
        turn = min(turn_budget.warning_turns(wanted, budget))
        self.write_grok(turn)
        env = dict(os.environ, **{turn_budget.STATE_ENV: str(self.state),
                                  session_records.ENV_FILE: str(self.records_file)})
        result = subprocess.run([sys.executable, str(POLICY_DIR / "turn_budget.py")],
                                input=json.dumps(self.grok_payload(turn)), env=env,
                                capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), turn_budget.warning(turn, budget))


class GrokNoGuessTest(GrokCase):
    """A Grok payload that does not name a subagent and its own transcript adds nothing."""

    def setUp(self):
        super().setUp()
        self.write_grok(150)

    def test_the_grok_main_session_gets_nothing(self):
        # The guide: `subagentType` is sent by "the events that can fire inside a subagent"
        # (:757), and the main session's payloads lack it (the capture's Stop payloads).
        payload = self.grok_payload(150)
        del payload["subagentType"]
        self.assertIsNone(self.answer(payload))

    def test_a_transcript_that_is_not_the_subagents_own_gets_nothing(self):
        # A SubagentStart's `sessionId` names the parent (#1221): an id is used only when the
        # transcript path names the same id as a subagent's, `subagents/<id>/<id>.jsonl`.
        parent = str(self.grok_dir / f"{GROK_PARENT}.jsonl")
        for extra in ({"sessionId": GROK_PARENT, "session_id": GROK_PARENT},
                      {"transcriptPath": parent, "transcript_path": parent},
                      {"sessionId": GROK_PARENT, "session_id": GROK_PARENT,
                       "transcriptPath": parent, "transcript_path": parent}):
            with self.subTest(extra=sorted(extra)):
                self.assertIsNone(self.answer(self.grok_payload(150, **extra)))

    def test_a_grok_type_without_a_claude_definition_gets_nothing(self):
        self.assertIsNone(self.answer(self.grok_payload(150, subagentType="scribe")))

    def test_an_unsafe_grok_id_or_type_is_never_used_as_a_path(self):
        for extra in ({"subagentType": "../implementer"},
                      {"sessionId": "../x", "session_id": "../x"}):
            with self.subTest(extra=extra):
                self.assertIsNone(self.answer(self.grok_payload(150, **extra)))
        self.assertFalse(self.state.exists())


class RuntimeTest(GrokCase):
    def test_a_claude_payload_is_counted_and_recorded_as_before_beside_grok(self):
        # #1220 AC2: a Claude Code subagent keeps its transcript, its id, and its record while
        # a Grok subagent of the same type warns in the same project.
        self.write_transcript(100)
        self.write_grok(100)
        claude, grok = self.answer(self.payload(100)), self.answer(self.grok_payload(100))
        self.assertEqual(claude, turn_budget.warning(100, 200))
        self.assertEqual(grok, turn_budget.warning(100, 200))
        self.assertEqual([(r["runtime"], r["agent_id"]) for r in self.records()],
                         [("claude", AGENT_ID), ("grok", GROK_ID)])
        self.assertEqual(sorted(p.name for p in self.state.iterdir()),
                         [f"{AGENT_ID}-100", f"{GROK_ID}-100"])


class GrokPreflightCarrierTest(unittest.TestCase):
    """#1220 AC3: under Grok Build the delivery preflight line reaches the session through
    `.grok/rules/grok-adapter.md`, because the Grok user guide discards an allowing
    `UserPromptSubmit` hook's output: "One current limit: stdout of an allowing hook is
    discarded (no `additionalContext`)" (10-hooks.md:121). That the rule carries the line is
    tested in `test_grok_rule.py` (the installer ships the rule when `runtimes` lists grok, Sprint 79d)."""

    def test_the_grok_adapter_docstring_states_the_guides_reason(self):
        # Read, not imported: the adapter calls policy.evaluate (test_project_isolation.py).
        import ast
        doc = ast.get_docstring(ast.parse((POLICY_DIR / "adapter_grok.py")
                                          .read_text(encoding="utf-8")), clean=False)
        section = doc[doc.index("Delivery preflight prompt hook (#716): not wired"):]
        self.assertIn("stdout of an allowing hook is discarded", section)
        self.assertIn("10-hooks.md:121", section)
        self.assertIn(".grok/rules/grok-adapter.md", section)
        # The earlier reasons were wrong: the guide lists UserPromptSubmit as able to block a
        # prompt (10-hooks.md:99), and Grok sends the alias `hook_event_name` (10-hooks.md:462).
        self.assertNotIn("passive", section)
        self.assertNotIn("which this camelCase payload lacks", section)


# The input of a `Skill` tool call as Claude Code 2.1 wrote it in a session transcript of this
# project (the `input` of the `tool_use` row named `Skill`, read 2026-12-25): the key is
# `skill`, as in the tool's schema. PostToolUse sends a call's input as `tool_input`
# (https://code.claude.com/docs/en/hooks#posttooluse). It is the tool call, not a captured hook
# payload: capturing one needs a hook of its own in `.claude/settings.json`.
SKILL_TOOL_INPUT = {"skill": "issue-triage"}


class SectionCase(GrokCase):
    """The project as a git checkout on a sprint branch with one linked worktree, and skill
    files in both, under `.agents/skills/` and the `.claude/skills/` mirror (#1829)."""

    SECTION = "references/2-roles.md"

    def setUp(self):
        super().setUp()
        for args in (("init", "-q", "-b", "feat/sprint-7-x"),
                     ("commit", "-q", "--allow-empty", "-m", "init"),
                     ("worktree", "add", "-q", "--detach",
                      str(self.root / ".claude" / "worktrees" / "agent-1"))):
            subprocess.run(GIT + list(args), cwd=self.root, check=True, capture_output=True)
        self.worktree = self.root / ".claude" / "worktrees" / "agent-1"
        for top in (self.root, self.worktree):
            for tree in (".agents", ".claude"):
                for skill in ("agent-delivery", "issue-triage"):
                    self.skill_file(top, tree, skill, "SKILL.md")
                self.skill_file(top, tree, "agent-delivery", self.SECTION)

    def skill_file(self, top, tree, skill, file):
        path = Path(top) / tree / "skills" / skill / file
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("# text\n")
        return path

    def call(self, tool, tool_input, **extra):
        """A subagent's PostToolUse payload of `tool`, run in the main checkout."""
        return self.payload(1, tool_name=tool, tool_input=tool_input,
                            **dict({"cwd": str(self.root)}, **extra))

    def read(self, path, **extra):
        return self.call("Read", {"file_path": str(path)}, **extra)

    def reads(self):
        return [r for r in self.records() if r["record"] == "section_read"]

    def named(self):
        return [(r["skill"], r["section"], r["how"]) for r in self.reads()]


class SectionReadTest(SectionCase):
    """#1829 AC1: a `Read` of a skill file writes one `section_read` record."""

    def test_a_reference_section_read_names_the_skill_the_number_and_the_reader(self):
        path = self.root / ".agents" / "skills" / "agent-delivery" / self.SECTION
        self.assertIsNone(self.answer(self.read(path)))
        [record] = self.records()
        self.assertEqual({k: record[k] for k in ("record", "skill", "section", "file", "how",
                                                 "tree", "session", "agent_type", "agent_id",
                                                 "runtime", "branch")},
                         {"record": "section_read", "skill": "agent-delivery", "section": 2,
                          "file": self.SECTION, "how": "read", "tree": ".agents",
                          "session": SESSION, "agent_type": "implementer",
                          "agent_id": AGENT_ID, "runtime": "claude",
                          "branch": "feat/sprint-7-x"})

    def test_a_skill_file_has_a_null_section(self):
        self.answer(self.read(self.root / ".agents" / "skills" / "issue-triage" / "SKILL.md"))
        [record] = self.reads()
        self.assertEqual((record["skill"], record["section"], record["file"]),
                         ("issue-triage", None, "SKILL.md"))

    def test_the_mirror_and_an_agents_worktree_are_read_as_the_same_skill(self):
        for top in (self.root, self.worktree):
            for tree in (".agents", ".claude"):
                self.answer(self.read(top / tree / "skills" / "agent-delivery" / self.SECTION,
                                      cwd=str(top)))
        self.assertEqual(self.named(), [("agent-delivery", 2, "read")] * 4)
        self.assertEqual([r["tree"] for r in self.reads()],
                         [".agents", ".claude", ".agents", ".claude"])

    def test_a_relative_path_is_read_from_the_working_directory(self):
        self.answer(self.read(".claude/skills/agent-delivery/SKILL.md",
                              cwd=str(self.worktree)))
        self.answer(self.read("skills/agent-delivery/SKILL.md",
                              cwd=str(self.worktree / ".claude")))
        self.assertEqual(self.named(), [("agent-delivery", None, "read")] * 2)

    def test_the_answer_of_the_call_is_what_it_was(self):
        path = self.root / ".agents" / "skills" / "agent-delivery" / self.SECTION
        self.write_transcript(150)
        plain = self.answer(self.payload(150))
        self.assertEqual(plain, turn_budget.warning(150, 200))
        for marker in self.state.iterdir():
            marker.unlink()
        self.records_file.unlink()
        payload = self.payload(150, tool_name="Read", tool_input={"file_path": str(path)},
                               cwd=str(self.root))
        self.assertEqual(self.answer(payload), plain)
        self.assertEqual(sorted(r["record"] for r in self.records()),
                         ["section_read", "turn_warning"])

    def test_a_grok_read_is_recorded_from_its_own_keys(self):
        # Grok names the tool `read_file` (`Read` maps to it, user guide 10-hooks.md:352) under
        # `toolName` and its input under `toolInput`, each with a snake_case alias (:739).
        path = str(self.root / ".agents" / "skills" / "agent-delivery" / self.SECTION)
        payload = self.grok_payload(1, toolName="read_file", toolInput={"file_path": path},
                                    cwd=str(self.root))
        del payload["tool_name"], payload["tool_input"]
        self.answer(payload)
        [record] = self.reads()
        self.assertEqual((record["skill"], record["section"], record["how"], record["runtime"],
                          record["agent_type"], record["agent_id"], record["session"]),
                         ("agent-delivery", 2, "read", "grok", "implementer", GROK_ID, GROK_ID))

    def test_grok_keys_that_disagree_record_nothing(self):
        path = str(self.root / ".agents" / "skills" / "agent-delivery" / self.SECTION)
        for extra in ({"toolName": "read_file", "tool_name": "write"},
                      {"toolName": "read_file", "tool_name": "read_file",
                       "toolInput": {"file_path": path}, "tool_input": {"file_path": "x"}}):
            with self.subTest(extra=sorted(extra)):
                self.answer(self.grok_payload(1, cwd=str(self.root), **dict(
                    {"toolInput": {"file_path": path}, "tool_input": {"file_path": path}},
                    **extra)))
                self.assertEqual(self.reads(), [])


class SectionOtherWaysTest(SectionCase):
    """#1829 AC2: a skill load and a command that names a skill file are recorded with their
    own value of `how`, so a certain read is told from a path a command only named."""

    def test_a_skill_load_is_recorded_as_a_skill(self):
        self.answer(self.call("Skill", dict(SKILL_TOOL_INPUT)))
        [record] = self.reads()
        self.assertEqual((record["skill"], record["section"], record["file"], record["how"],
                          record["tree"]), ("issue-triage", None, "SKILL.md", "skill", None))

    def test_a_skill_the_project_does_not_hold_is_not_recorded(self):
        for name in ("dataviz", "plugin:issue-triage", "../issue-triage", "", None, 3,
                     "issue-triage/SKILL.md"):
            with self.subTest(skill=name):
                self.answer(self.call("Skill", {"skill": name}))
        self.assertEqual(self.reads(), [])

    def test_a_command_that_names_skill_files_is_recorded_as_a_command(self):
        command = (f"cat .agents/skills/agent-delivery/{self.SECTION} "
                   f"'{self.worktree}/.claude/skills/issue-triage/SKILL.md'; "
                   f"wc -c <.agents/skills/agent-delivery/{self.SECTION}")
        self.answer(self.call("Bash", {"command": command}))
        self.assertEqual(self.named(), [("agent-delivery", 2, "command"),
                                        ("issue-triage", None, "command")])
        self.assertEqual([r["tree"] for r in self.reads()], [".agents", ".claude"])

    def test_a_grok_command_is_recorded(self):
        command = f"cat .agents/skills/agent-delivery/{self.SECTION}"
        for tool in ("run_terminal_command", "Shell"):
            self.answer(self.grok_payload(1, toolName=tool, tool_name=tool, cwd=str(self.root),
                                          toolInput={"command": command},
                                          tool_input={"command": command}))
        self.assertEqual(self.named(), [("agent-delivery", 2, "command")] * 2)

    def test_a_command_records_at_most_the_cap_of_files(self):
        for number in range(3, 3 + 2 * turn_budget.SECTION_READS_PER_CALL):
            self.skill_file(self.root, ".agents", "agent-delivery", f"references/{number}-x.md")
        command = "cat " + " ".join(
            f".agents/skills/agent-delivery/references/{number}-x.md"
            for number in range(3, 3 + 2 * turn_budget.SECTION_READS_PER_CALL))
        self.answer(self.call("Bash", {"command": command}))
        self.assertEqual(len(self.reads()), turn_budget.SECTION_READS_PER_CALL)

    def test_a_command_that_names_no_skill_file_records_nothing(self):
        for command in ("ls .agents/skills/agent-delivery/references",
                        "cat .agents/skills/agent-delivery/references/9-missing.md",
                        "cat .agents/skills/agent-delivery/SKILL.md.bak",
                        "cat x.agents/skills/agent-delivery/SKILL.md",
                        "cat docs/.agents/skills/agent-delivery/SKILL.md",
                        "cat /nowhere/.agents/skills/agent-delivery/SKILL.md", "", None):
            with self.subTest(command=command):
                self.answer(self.call("Bash", {"command": command}))
        self.assertEqual(self.reads(), [])


class SectionNoRecordTest(SectionCase):
    """#1829 AC3: the main session's reads are recorded without an agent; any other call, a
    path outside the skill directories, records switched off, and an error record nothing and
    leave the hook's answer as it was."""

    def path(self):
        return self.root / ".agents" / "skills" / "agent-delivery" / self.SECTION

    def test_the_main_session_is_recorded_with_a_null_agent(self):
        payload = self.read(self.path())
        del payload["agent_id"], payload["agent_type"]
        self.assertIsNone(self.answer(payload))
        [record] = self.records()
        self.assertEqual((record["record"], record["agent_type"], record["agent_id"],
                          record["session"], record["skill"], record["section"]),
                         ("section_read", None, None, SESSION, "agent-delivery", 2))
        self.assertFalse(self.state.exists())

    def test_the_grok_main_session_is_recorded_with_a_null_agent(self):
        payload = self.grok_payload(1, toolName="read_file", tool_name="read_file",
                                    toolInput={"file_path": str(self.path())},
                                    tool_input={"file_path": str(self.path())},
                                    cwd=str(self.root), sessionId=GROK_PARENT,
                                    session_id=GROK_PARENT)
        del payload["subagentType"]
        self.assertIsNone(self.answer(payload))
        [record] = self.reads()
        self.assertEqual((record["agent_type"], record["agent_id"], record["session"],
                          record["runtime"]), (None, None, GROK_PARENT, "grok"))

    def test_an_unsafe_agent_or_session_name_is_recorded_as_null(self):
        self.answer(self.read(self.path(), agent_id="../x", session_id="a b\n"))
        self.answer(self.read(self.path(), agent_type="../x"))
        self.assertEqual([(r["agent_type"], r["agent_id"], r["session"]) for r in self.reads()],
                         [("implementer", None, None), (None, None, SESSION)])

    def test_another_tool_records_nothing(self):
        path = str(self.path())
        for tool, tool_input in (("Edit", {"file_path": path}), ("Write", {"file_path": path}),
                                 ("Grep", {"path": path, "pattern": "x"}),
                                 ("Glob", {"pattern": path}), ("Read", {"path": path}),
                                 ("Read", {}), ("Read", None), ("Read", {"file_path": 3}),
                                 ("Bash", {"file_path": path}), (None, {"file_path": path})):
            with self.subTest(tool=tool, tool_input=tool_input):
                self.answer(self.call(tool, tool_input))
        self.assertEqual(self.records(), [])

    def test_a_path_outside_the_skill_directories_records_nothing(self):
        other = self.tmp / "other"
        subprocess.run(GIT + ["init", "-q", str(other)], check=True, capture_output=True)
        paths = [self.skill_file(other, ".agents", "agent-delivery", "SKILL.md"),
                 self.skill_file(self.root / "docs", ".agents", "agent-delivery", "SKILL.md"),
                 self.skill_file(self.root, ".agents", "agent-delivery", "references/notes.md"),
                 self.skill_file(self.root, ".agents", "agent-delivery", "README.md"),
                 self.skill_file(self.root, ".agents", "agent-delivery", "SKILL.md.bak"),
                 self.skill_file(self.root, ".agents", "agent-delivery",
                                 "references/deep/2-roles.md"),
                 self.skill_file(self.root, ".grok", "agent-delivery", "SKILL.md"),
                 self.root / ".agents" / "skills" / "agent-delivery" / "references/8-gone.md",
                 self.root / ".agents" / "config.json", self.root / "README.md"]
        for path in paths:
            with self.subTest(path=str(path)):
                self.answer(self.read(path))
        self.assertEqual(self.records(), [])

    def test_a_project_outside_a_checkout_records_nothing(self):
        bare = self.tmp / "bare"
        path = self.skill_file(bare, ".agents", "agent-delivery", "SKILL.md")
        self.assertIsNone(turn_budget.answer(self.read(path, cwd=str(bare)), bare))
        self.assertEqual(self.records(), [])

    def test_records_off_writes_nothing_and_still_warns(self):
        self.config({"agent_records": False})
        self.write_transcript(150)
        payload = self.payload(150, tool_name="Read", cwd=str(self.root),
                               tool_input={"file_path": str(self.path())})
        self.assertEqual(self.answer(payload), turn_budget.warning(150, 200))
        self.assertEqual(self.records(), [])

    def test_an_error_while_recording_leaves_the_warning_and_the_notice(self):
        self.write_transcript(150)
        payload = self.payload(150, tool_name="Read", cwd=str(self.root),
                               tool_input={"file_path": str(self.path())})
        for name in ("skill_files", "load_config"):
            with self.subTest(raises=name), \
                    mock.patch.object(turn_budget, "output_notice", return_value="notice"), \
                    mock.patch.object(turn_budget, "turn_warning", return_value="warning"), \
                    mock.patch.object(turn_budget, name, side_effect=RuntimeError("boom")):
                self.assertEqual(self.answer(payload), turn_budget.context("warning\nnotice"))
        with mock.patch.object(session_records, "_append", side_effect=OSError("full")):
            self.assertEqual(self.answer(payload), turn_budget.warning(150, 200))
        self.assertEqual(self.records(), [])

    def test_the_hook_script_records_a_main_session_read_and_prints_nothing(self):
        # The script reads this checkout: its own skill file, and its own config.
        path = REPO_ROOT / ".agents" / "skills" / "agent-delivery" / "SKILL.md"
        payload = {"hook_event_name": "PostToolUse", "session_id": SESSION,
                   "transcript_path": str(self.main_transcript), "cwd": str(REPO_ROOT),
                   "tool_name": "Read", "tool_input": {"file_path": str(path)},
                   "tool_use_id": "toolu_1_0"}
        env = dict(os.environ, **{turn_budget.STATE_ENV: str(self.state),
                                  session_records.ENV_FILE: str(self.records_file)})
        result = subprocess.run([sys.executable, str(POLICY_DIR / "turn_budget.py")],
                                input=json.dumps(payload), env=env, capture_output=True,
                                text=True, timeout=10)
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))
        # A fresh install is no git checkout: its skill files are in no project, so no record.
        recorded = (session_records.enabled(turn_budget.load_config(REPO_ROOT))
                    and session_records.main_checkout(REPO_ROOT) is not None
                    and (REPO_ROOT / ".git").exists())
        wanted = [("agent-delivery", None, "read")] if recorded else []
        self.assertEqual(self.named(), wanted)
        self.assertEqual([(r["agent_type"], r["agent_id"]) for r in self.reads()],
                         [(None, None)] * len(wanted))


class SectionReadDocsTest(unittest.TestCase):
    """#1829 AC5: each place that describes the hook's records names the `section_read`
    record, what it cannot see, and that `.claude/settings.json` needs no change."""

    WANTED = ("`section_read`", "through a pipe", "a tool the hook does not name",
              "`.claude/settings.json` needs no change")

    def line(self, path, start):
        [line] = [line for line in (REPO_ROOT / path).read_text(encoding="utf-8").splitlines()
                  if line.startswith(start)]
        return line

    def check(self, text):
        text = " ".join(text.split())
        for wanted in self.WANTED:
            with self.subTest(wanted=wanted):
                self.assertIn(wanted, text)

    def test_the_session_records_docstring(self):
        self.check(session_records.__doc__)

    def test_the_turn_budget_row_of_section_12(self):
        self.check(self.line(".agents/skills/agent-delivery/references/"
                             "12-hook-notices-and-records.md", "| A turn-budget warning"))

    # The template's README: a project the template is installed in has its own.
    @unittest.skipUnless((REPO_ROOT / "VERSION").is_file(), "not a template checkout")
    def test_the_turn_budget_paragraph_of_the_readme(self):
        self.check(self.line("README.md", "Claude Code's turn-budget hook"))

    @unittest.skipUnless((REPO_ROOT / "VERSION").is_file(), "not a template checkout")
    def test_the_agent_records_paragraph_of_the_readme(self):
        self.check(self.line("README.md", "**Agent records**"))


class WiringTest(unittest.TestCase):
    def test_the_post_tool_use_entry_has_no_matcher(self):
        # #1829: the hook sees every tool call, so the section reads need no settings change.
        settings = json.loads((REPO_ROOT / ".claude" / "settings.json").read_text())
        [entry] = [e for e in settings["hooks"]["PostToolUse"]
                   if any("turn_budget.py" in h["command"] for h in e["hooks"])]
        self.assertNotIn("matcher", entry)

    def test_claude_settings_run_the_hook_on_post_tool_use(self):
        settings = json.loads((REPO_ROOT / ".claude" / "settings.json").read_text())
        entries = settings["hooks"]["PostToolUse"]
        commands = [h["command"] for e in entries for h in e["hooks"]]
        self.assertEqual(commands.count(
            'python3 "$CLAUDE_PROJECT_DIR/.agents/policy/turn_budget.py"'), 1)
        hook = next(h for e in entries for h in e["hooks"] if "turn_budget.py" in h["command"])
        self.assertNotIn("onFailure", hook)  # a failure must never block a tool call
        self.assertLessEqual(hook["timeout"], 10)

    @runtime_table.skip_unless_listed("grok")
    def test_the_grok_hook_file_runs_the_claude_entry_on_post_tool_use(self):
        # #1220: `.grok/hooks/policy.json` runs the hook as `.claude/settings.json` does, so it
        # keeps running when Claude compatibility is off (`[compat.claude] hooks = false`,
        # 10-hooks.md:84), and "a handler that several selected groups name runs once per
        # call" while it is on: the same command, the same way (10-hooks.md:360). No
        # matcher, so it runs after every tool call; a timeout, since Grok "defaults observe
        # hooks to 5 seconds" (10-hooks.md:746).
        claude = json.loads((REPO_ROOT / ".claude" / "settings.json").read_text())["hooks"]
        grok = json.loads((REPO_ROOT / runtime_table.files("grok", "project")[0])
                          .read_text(encoding="utf-8"))["hooks"]
        self.assertIn("PostToolUse", grok)
        self.assertEqual(grok["PostToolUse"], claude["PostToolUse"])


MIGRATIONS = REPO_ROOT / "scripts" / "install_migrations.json"
# What `install.sh` needs to run from this checkout (#1080): the migrations table and the root
# VERSION it refuses to run without. A project that installed the template has neither.
TEMPLATE_SOURCES = ("scripts/install_migrations.json", "VERSION")


def template_skip_reason(root):
    """Why the installer tests cannot run from `root`, naming each missing source; else ""."""
    missing = [name for name in TEMPLATE_SOURCES if not (Path(root) / name).is_file()]
    if not missing:
        return ""
    return (f"not a template checkout: {' and '.join(missing)} missing, so install.sh "
            "cannot run from it")


INSTALLER_SKIP = template_skip_reason(REPO_ROOT)


class TemplateSourcesTest(unittest.TestCase):
    """The installer tests skip, naming what is missing, outside a template checkout (#1080)."""

    def test_the_reason_names_each_missing_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertEqual(
                template_skip_reason(root), "not a template checkout: "
                "scripts/install_migrations.json and VERSION missing, so install.sh cannot "
                "run from it")
            (root / "scripts").mkdir()
            (root / "scripts" / "install_migrations.json").write_text("{}")
            reason = template_skip_reason(root)
            self.assertIn("VERSION", reason)
            self.assertNotIn("install_migrations.json", reason)
            (root / "VERSION").write_text("0.0.0\n")
            self.assertEqual(template_skip_reason(root), "")


@unittest.skipUnless(MIGRATIONS.is_file(), "a project may set its own turn_warnings")
class TemplateConfigTest(unittest.TestCase):
    def test_the_template_config_holds_the_default(self):
        config = json.loads((REPO_ROOT / ".agents" / "config.json").read_text())
        self.assertEqual(config.get("turn_warnings"), list(turn_budget.DEFAULT_FRACTIONS))


@unittest.skipIf(INSTALLER_SKIP, INSTALLER_SKIP)
class InstallerTest(unittest.TestCase):
    """`install.sh --update` adds turn_warnings through scripts/install_migrations.json."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp))
        self.target = self.tmp / "project"
        result = self.install("--non-interactive")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def install(self, *args, answers=None):
        return subprocess.run(
            ["bash", str(REPO_ROOT / "scripts" / "install.sh"), "--target", str(self.target),
             *args], input=answers, stdin=subprocess.DEVNULL if answers is None else None,
            capture_output=True, text=True, timeout=120, check=False)

    def config(self):
        return json.loads((self.target / ".agents" / "config.json").read_text())

    def set_config(self, drop=(), **values):
        config = self.config()
        for key in drop:
            config.pop(key, None)
        config.update(values)
        (self.target / ".agents" / "config.json").write_text(json.dumps(config))

    def test_the_migration_row_holds_the_default(self):
        rows = [row for row in json.loads(MIGRATIONS.read_text())["migrations"]
                if row["key"] == "turn_warnings"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(tuple(rows[0]["default"]), turn_budget.DEFAULT_FRACTIONS)
        self.assertIn("#952", rows[0]["ref"])

    def test_a_fresh_install_writes_the_default(self):
        self.assertEqual(self.config()["turn_warnings"], [0.5, 0.75, 0.9])

    def test_an_update_reports_and_adds_the_new_setting(self):
        self.set_config(drop=("turn_warnings",), template_version="0.29.0")
        result = self.install("--update", "--non-interactive")
        output = result.stdout + result.stderr
        self.assertEqual(result.returncode, 0, output)
        self.assertIn("New settings since v0.29.0", output)
        self.assertIn("turn_warnings = [0.5, 0.75, 0.9]", output)
        self.assertEqual(self.config()["turn_warnings"], [0.5, 0.75, 0.9])

    def test_an_update_keeps_turn_warnings_false(self):
        self.set_config(turn_warnings=False)
        result = self.install("--update", "--non-interactive")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIs(self.config()["turn_warnings"], False)

    def test_an_interactive_update_takes_false_or_other_fractions(self):
        for answer, expected in (("false", False), ("[0.6, 0.8]", [0.6, 0.8])):
            with self.subTest(answer=answer):
                self.set_config(drop=("turn_warnings",), template_version="0.29.0")
                # Eleven existing prompts, then the one new key.
                result = self.install("--update", answers="\n" * 11 + answer + "\n")
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(self.config()["turn_warnings"], expected)

    def test_an_invalid_answer_changes_nothing(self):
        for answer in ("[1.5]", "[]", "0.5", "true", '["0.5"]'):
            with self.subTest(answer=answer):
                self.set_config(drop=("turn_warnings",), template_version="0.29.0")
                before = (self.target / ".agents" / "config.json").read_text()
                result = self.install("--update", answers="\n" * 11 + answer + "\n")
                self.assertNotEqual(result.returncode, 0, result.stdout)
                self.assertIn("turn_warnings must be false or a JSON list", result.stderr)
                self.assertEqual((self.target / ".agents" / "config.json").read_text(), before)


if __name__ == "__main__":
    unittest.main()
