"""Tests for session_records.py: the agent session and policy decision records (#584).

Run: python3 -m unittest discover -s .agents/policy/tests -p 'test_session_records.py'
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

POLICY_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(POLICY_DIR))

import session_records  # noqa: E402
from script_harness import QUIET_GIT  # noqa: E402

GIT = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false"]


def bounded_call(case, function, *args):
    """`session_records.<function>(*args)` in a child process that must finish within 5 s."""
    code = (f"import json, sys; sys.path.insert(0, {str(POLICY_DIR)!r}); import session_records; "
            f"print(json.dumps(session_records.{function}(*{args!r}"
            + (", {}, 'deny', 'r', 'c'" if function.startswith("record_") else "") + ")))")
    env = {k: v for k, v in os.environ.items() if k != session_records.ENV_FILE}
    try:
        result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                                env=env, timeout=5)
    except subprocess.TimeoutExpired:
        case.fail(f"{function} blocked for 5 s")
    case.assertEqual(result.returncode, 0, result.stderr)
    return json.loads(result.stdout)


class Checkout:
    """A main checkout on `feat/sprint-7-x` and a linked worktree on a ticket branch."""

    def __init__(self, case):
        self.root = Path(tempfile.mkdtemp()).resolve()
        case.addCleanup(shutil.rmtree, self.root)
        env = dict(os.environ, **QUIET_GIT)
        run = lambda *args, cwd=self.root: subprocess.run(  # noqa: E731
            GIT + list(args), cwd=cwd, env=env, check=True, capture_output=True)
        run("init", "-q", "-b", "feat/sprint-7-x")
        run("commit", "-q", "--allow-empty", "-m", "init")
        self.worktree = self.root / ".claude" / "worktrees" / "agent-1"
        run("worktree", "add", "-q", "-b", "feat/ticket-7.2-y", str(self.worktree))

    def records(self):
        path = self.root / session_records.RECORDS_FILE
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


class RecordsFileTest(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.dict(os.environ)
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop(session_records.ENV_FILE, None)

    def test_a_worktree_records_into_its_main_checkout(self):
        checkout = Checkout(self)
        (checkout.worktree / "src").mkdir()
        self.assertEqual(session_records.records_file(checkout.worktree / "src"),
                         checkout.root / session_records.RECORDS_FILE)
        self.assertEqual(session_records.records_file(checkout.root),
                         checkout.root / session_records.RECORDS_FILE)

    def test_the_branch_is_the_one_checked_out_where_the_hook_ran(self):
        checkout = Checkout(self)
        self.assertEqual(session_records.branch_of(checkout.worktree), "feat/ticket-7.2-y")
        self.assertEqual(session_records.branch_of(checkout.root), "feat/sprint-7-x")

    def test_outside_a_checkout_nothing_is_resolved(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        self.assertIsNone(session_records.records_file(tmp))
        self.assertIsNone(session_records.branch_of(tmp))

    def test_the_project_directory_wins_over_the_hook_directory(self):
        # A session working in another checkout, or in a `.git` it planted, still records
        # into the main checkout of the project it belongs to.
        checkout = Checkout(self)
        other = Checkout(self)
        self.assertEqual(session_records.records_file(other.root, project_dir=checkout.worktree),
                         checkout.root / session_records.RECORDS_FILE)

    def test_a_project_directory_outside_a_checkout_falls_back_to_the_hook_directory(self):
        checkout = Checkout(self)
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        self.assertEqual(session_records.records_file(checkout.worktree, project_dir=tmp),
                         checkout.root / session_records.RECORDS_FILE)
        self.assertEqual(session_records.records_file(checkout.worktree, project_dir=""),
                         checkout.root / session_records.RECORDS_FILE)

    def test_the_environment_names_another_file(self):
        os.environ[session_records.ENV_FILE] = "/tmp/elsewhere.jsonl"
        self.assertEqual(session_records.records_file("/nonexistent"), Path("/tmp/elsewhere.jsonl"))


class EscapeTest(unittest.TestCase):
    def test_control_characters_are_escaped(self):
        self.assertEqual(session_records.bounded("a\x1b[31mb\nc\td\x7f", 100),
                         "a\\x1b[31mb\\x0ac\\x09d\\x7f")

    def test_line_and_direction_controls_are_escaped(self):
        self.assertEqual(session_records.bounded("a\u2028b\u202ec", 100), "a\\u2028b\\u202ec")

    def test_a_long_text_is_truncated_with_the_count_it_drops(self):
        self.assertEqual(session_records.bounded("x" * 12, 5), "xxxxx... [7 more]")

    def test_the_bound_applies_before_escaping(self):
        self.assertEqual(session_records.bounded("\n" * 3, 2), "\\x0a\\x0a... [1 more]")


class RecordTest(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.dict(os.environ)
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop(session_records.ENV_FILE, None)
        self.checkout = Checkout(self)

    def test_a_decision_record_carries_who_what_and_why(self):
        self.assertTrue(session_records.record_decision(
            self.checkout.worktree, {}, "deny", "No local merges.", "git merge x\n",
            agent_type="implementer", agent_id="a1", runtime="claude"))
        [record] = self.checkout.records()
        self.assertEqual({k: record[k] for k in ("record", "action", "reason", "command",
                                                 "agent_type", "agent_id", "branch", "runtime")},
                         {"record": "decision", "action": "deny", "reason": "No local merges.",
                          "command": "git merge x\\x0a", "agent_type": "implementer",
                          "agent_id": "a1", "branch": "feat/ticket-7.2-y", "runtime": "claude"})
        self.assertEqual(record["v"], session_records.FORMAT)
        self.assertRegex(record["time"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\+00:00$")

    def test_a_session_record_carries_the_event_and_outcome(self):
        session_records.record_session(self.checkout.root, {}, "start", agent_type="reviewer",
                                       agent_id="a2", runtime="claude")
        session_records.record_session(self.checkout.worktree, {}, "stop", agent_type="reviewer",
                                       agent_id="a2", outcome="blocked", blocked_by=["guard"],
                                       transcript="/t/a2.jsonl", runtime="claude")
        start, stop = self.checkout.records()
        self.assertEqual((start["record"], start["event"], start["agent_id"], start["branch"]),
                         ("session", "start", "a2", "feat/sprint-7-x"))
        self.assertNotIn("outcome", start)
        self.assertEqual((stop["event"], stop["outcome"], stop["blocked_by"], stop["transcript"],
                          stop["branch"]),
                         ("stop", "blocked", ["guard"], "/t/a2.jsonl", "feat/ticket-7.2-y"))

    def test_the_config_switch_turns_recording_off(self):
        self.assertFalse(session_records.record_decision(self.checkout.root,
                                                         {"agent_records": False},
                                                         "ask", "r", "c"))
        self.assertEqual(self.checkout.records(), [])

    def test_a_write_error_is_swallowed(self):
        target = self.checkout.root / session_records.RECORDS_FILE
        target.parent.mkdir(parents=True)
        target.mkdir()  # a directory where the file should be: open() fails
        self.assertFalse(session_records.record_decision(self.checkout.root, {}, "deny", "r", "c"))

    def test_an_unexpected_error_is_swallowed(self):
        with mock.patch.object(session_records, "branch_of", side_effect=RuntimeError("boom")):
            self.assertFalse(session_records.record_decision(self.checkout.root, {}, "deny",
                                                             "r", "c"))
            self.assertFalse(session_records.record_session(self.checkout.root, {}, "stop"))

    def test_a_fifo_at_the_records_path_does_not_block(self):
        # open() for writing on a FIFO waits for a reader: the write must skip it instead.
        target = self.checkout.root / session_records.RECORDS_FILE
        target.parent.mkdir(parents=True)
        os.mkfifo(target)
        self.assertFalse(bounded_call(self, "record_decision", str(self.checkout.root)))

    def test_a_fifo_at_head_does_not_block(self):
        head = self.checkout.worktree / ".git"
        git_dir = Path(head.read_text(encoding="utf-8").split(":", 1)[1].strip())
        (git_dir / "HEAD").unlink()
        os.mkfifo(git_dir / "HEAD")
        self.assertFalse(bounded_call(self, "branch_of", str(self.checkout.worktree)))

    def test_a_symlinked_records_file_is_not_written_through(self):
        outside = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, outside)
        (outside / "victim").write_text("")
        target = self.checkout.root / session_records.RECORDS_FILE
        target.parent.mkdir(parents=True)
        target.symlink_to(outside / "victim")
        self.assertFalse(session_records.record_decision(self.checkout.root, {}, "deny", "r", "c"))
        self.assertEqual((outside / "victim").read_text(), "")

    def test_a_symlinked_state_directory_is_not_written_through(self):
        outside = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, outside)
        state = self.checkout.root / session_records.RECORDS_FILE.parent
        state.parent.mkdir(parents=True)
        state.symlink_to(outside, target_is_directory=True)
        self.assertFalse(session_records.record_decision(self.checkout.root, {}, "deny", "r", "c"))
        self.assertEqual(list(outside.iterdir()), [])

    def test_a_hardlinked_records_file_is_not_appended_to(self):
        # A hard link cannot be refused by O_NOFOLLOW: its link count gives it away.
        outside = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, outside)
        (outside / "victim").write_text("")
        target = self.checkout.root / session_records.RECORDS_FILE
        target.parent.mkdir(parents=True)
        try:
            os.link(outside / "victim", target)
        except OSError as exc:  # another file system: no hard link can cross it
            self.skipTest(f"no hard link here: {exc}")
        self.assertFalse(session_records.record_decision(self.checkout.root, {}, "deny", "r", "c"))
        self.assertEqual((outside / "victim").read_text(), "")

    def test_append_line_is_the_shared_safe_write(self):
        # The verdict record of the Claude Code adapter uses the same helper (#605).
        base = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, base)
        self.assertTrue(session_records.append_line(base, ("a", "b"), "f.jsonl", b"x\n"))
        self.assertTrue(session_records.append_line(base, ("a", "b"), "f.jsonl", b"y\n"))
        path = base / "a" / "b" / "f.jsonl"
        self.assertEqual((path.read_bytes(), path.stat().st_mode & 0o777), (b"x\ny\n", 0o600))
        os.unlink(path)
        os.mkfifo(path)
        with self.assertRaises(OSError):  # no reader: refused at once, never waited for
            session_records.append_line(base, ("a", "b"), "f.jsonl", b"z\n")

    def test_the_file_is_created_private(self):
        session_records.record_decision(self.checkout.root, {}, "deny", "r", "c")
        mode = (self.checkout.root / session_records.RECORDS_FILE).stat().st_mode & 0o777
        self.assertEqual(mode, 0o600)

    def test_a_file_at_the_size_cap_is_not_appended_to(self):
        with mock.patch.object(session_records, "MAX_BYTES", 200):
            while session_records.record_decision(self.checkout.root, {}, "ask", "r", "c" * 40):
                pass
            path = self.checkout.root / session_records.RECORDS_FILE
            size = path.stat().st_size
            self.assertGreaterEqual(size, 200)
            self.assertLess(size, 200 + 400)
            self.assertFalse(session_records.record_decision(self.checkout.root, {}, "ask", "r", "c"))
            self.assertEqual(path.stat().st_size, size)

    def test_the_size_cap_is_five_megabytes(self):
        self.assertEqual(session_records.MAX_BYTES, 5 * 1024 * 1024)

    def test_records_append(self):
        for n in range(3):
            session_records.record_decision(self.checkout.root, {}, "ask", "r", f"c{n}")
        self.assertEqual([r["command"] for r in self.checkout.records()], ["c0", "c1", "c2"])


class DenyRedoRecordTest(unittest.TestCase):
    """#1238 AC1: `record_deny_redo` is the public writer of a `deny_redo` record, into a
    scratch records file (ENV_FILE), never the checkout's own."""

    def setUp(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        self.file = tmp / "records.jsonl"
        patcher = mock.patch.dict(os.environ, {session_records.ENV_FILE: str(self.file)})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.checkout = Checkout(self)

    def records(self):
        if not self.file.exists():
            return []
        return [json.loads(line) for line in self.file.read_text(encoding="utf-8").splitlines()]

    def test_the_file_route_records_the_written_path(self):
        self.assertTrue(session_records.record_deny_redo(
            self.checkout.worktree, {}, "file", "printf x > a.json\n", "No writes.", "Write",
            path="a.json", transcript="/t/a1.jsonl", agent_type="implementer", agent_id="a1",
            runtime="claude"))
        [record] = self.records()
        self.assertEqual({k: record[k] for k in ("record", "route", "command", "reason", "tool",
                                                 "path", "transcript", "agent_type", "agent_id",
                                                 "runtime", "branch")},
                         {"record": "deny_redo", "route": "file",
                          "command": "printf x > a.json\\x0a", "reason": "No writes.",
                          "tool": "Write", "path": "a.json", "transcript": "/t/a1.jsonl",
                          "agent_type": "implementer", "agent_id": "a1", "runtime": "claude",
                          "branch": "feat/ticket-7.2-y"})
        self.assertNotIn("redo", record)
        self.assertEqual(record["v"], session_records.FORMAT)

    def test_the_command_route_records_the_command_run(self):
        self.assertTrue(session_records.record_deny_redo(
            self.checkout.root, {}, "command", "gh pr merge 3", "r", "Bash",
            redo="gh pr merge 3 --squash"))
        [record] = self.records()
        self.assertEqual((record["route"], record["redo"], record["agent_id"]),
                         ("command", "gh pr merge 3 --squash", None))
        self.assertNotIn("path", record)

    def test_each_text_is_bounded(self):
        session_records.record_deny_redo(self.checkout.root, {}, "file", "c" * 400, "r" * 400,
                                         "Edit", path="p" * 400)
        [record] = self.records()
        for name, limit in (("command", session_records.COMMAND_LIMIT),
                            ("reason", session_records.REASON_LIMIT),
                            ("path", session_records.COMMAND_LIMIT)):
            with self.subTest(field=name):
                self.assertTrue(record[name].endswith(f"... [{400 - limit} more]"))

    def test_the_config_switch_and_an_error_write_nothing(self):
        self.assertFalse(session_records.record_deny_redo(
            self.checkout.root, {"agent_records": False}, "file", "c", "r", "Edit", path="p"))
        with mock.patch.object(session_records, "branch_of", side_effect=RuntimeError("boom")):
            self.assertFalse(session_records.record_deny_redo(
                self.checkout.root, {}, "file", "c", "r", "Edit", path="p"))
        self.assertEqual(self.records(), [])


class PayloadIdentityTest(unittest.TestCase):
    """Who a hook payload names, for its record (#1122): Claude Code's `agent_type` and
    `agent_id`, or Grok Build's `subagentType` and `subagentId`, never its `sessionId`
    (#1221)."""

    GROK = {"hookEventName": "subagent_stop", "hook_event_name": "SubagentStop",
            "sessionId": "grok-session-7", "cwd": "/w"}

    def identity(self, payload, runtime="claude"):
        return session_records.payload_identity(payload, runtime)

    def test_a_claude_code_subagent_is_named_by_agent_type_and_agent_id(self):
        payload = {"hook_event_name": "SubagentStop", "agent_type": "reviewer", "agent_id": "a1"}
        self.assertEqual(self.identity(payload), ("reviewer", "a1", "claude"))

    def test_the_claude_code_main_session_is_named_by_nothing(self):
        self.assertEqual(self.identity({"hook_event_name": "Stop"}), (None, None, "claude"))

    def test_a_grok_subagent_is_named_by_subagent_type_and_subagent_id(self):
        payload = dict(self.GROK, subagentType="implementer", subagentId="sub-3")
        self.assertEqual(self.identity(payload), ("implementer", "sub-3", "grok"))

    def test_a_grok_subagent_without_a_subagent_id_has_no_agent_id(self):
        # #1221 (ticket #1173, AC4): the `sessionId` names the session the subagents share,
        # so it is no subagent's id. The record keeps the role and an unknown (null) id.
        payload = dict(self.GROK, subagentType="reviewer")
        self.assertEqual(self.identity(payload), ("reviewer", None, "grok"))

    def test_two_grok_subagents_of_one_session_never_share_an_agent_id(self):
        first = dict(self.GROK, subagentType="reviewer")
        second = dict(self.GROK, subagentType="implementer")
        ids = [self.identity(payload)[1] for payload in (first, second)]
        self.assertEqual(ids, [None, None])
        self.assertNotIn(self.GROK["sessionId"], ids)

    def test_a_grok_subagent_without_an_id_is_recorded_with_a_null_agent_id(self):
        checkout = Checkout(self)
        payload = dict(self.GROK, subagentType="reviewer")
        agent_type, agent_id, runtime = self.identity(payload)
        with mock.patch.dict(os.environ):
            os.environ.pop(session_records.ENV_FILE, None)
            self.assertTrue(session_records.record_session(
                checkout.root, {}, "start", agent_type=agent_type, agent_id=agent_id,
                runtime=runtime))
        [record] = checkout.records()
        self.assertEqual((record["agent_type"], record["agent_id"], record["runtime"]),
                         ("reviewer", None, "grok"))

    def test_a_grok_main_session_names_no_agent(self):
        # Its sessionId names the main session, which the records keep as null.
        self.assertEqual(self.identity(dict(self.GROK)), (None, None, "grok"))

    def test_claude_fields_win_when_both_are_present(self):
        payload = dict(self.GROK, subagentType="implementer", subagentId="sub-3",
                       agent_type="reviewer", agent_id="a1")
        self.assertEqual(self.identity(payload), ("reviewer", "a1", "grok"))

    def test_a_value_that_is_not_text_names_nothing(self):
        payload = dict(self.GROK, subagentType=["reviewer"], subagentId={"id": 1})
        self.assertEqual(self.identity(payload), (None, None, "grok"))


def assistant(model, **extra):
    """One assistant row of a Claude Code subagent transcript, naming its model."""
    row = {"type": "assistant", "isSidechain": True, "agentId": "a1",
           "message": {"id": "msg_1", "role": "assistant", "model": model,
                       "content": [{"type": "text", "text": "working"}]}}
    row.update(extra)
    return row


USER = {"type": "user", "message": {"role": "user", "content": "brief"}}


def write_transcript(path, *rows):
    path.write_text("".join((row if isinstance(row, str) else json.dumps(row)) + "\n"
                            for row in rows), encoding="utf-8")
    return path


class TranscriptModelTest(unittest.TestCase):
    """The model a subagent's transcript names (#1173 AC1): `transcript_models(path)` gives
    (the model of the last assistant turn, the distinct models in order of first use)."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.path = self.tmp / "agent-a1.jsonl"

    def models(self, *rows):
        return session_records.transcript_models(str(write_transcript(self.path, *rows)))

    def test_the_model_of_the_assistant_turns_is_read(self):
        self.assertEqual(self.models(USER, assistant("claude-opus-5-5"), USER,
                                     assistant("claude-opus-5-5")),
                         ("claude-opus-5-5", ["claude-opus-5-5"]))

    def test_a_session_on_two_models_keeps_the_last_and_the_distinct_set_in_order(self):
        # A per-call override or a fallback: the record names the model the session ended
        # on, and every model it used, so a tier that ran only in part is still visible.
        self.assertEqual(self.models(assistant("claude-sonnet-5"), assistant("claude-opus-5-5"),
                                     assistant("claude-sonnet-5"), USER),
                         ("claude-sonnet-5", ["claude-sonnet-5", "claude-opus-5-5"]))

    def test_rows_that_are_no_model_turn_are_skipped(self):
        # The runtime's own error row names `<synthetic>`, not a model that ran.
        rows = (assistant("claude-opus-5-5"),
                assistant("<synthetic>", isApiErrorMessage=True),
                assistant("<synthetic>"),
                {"type": "user", "message": {"role": "user", "model": "claude-haiku-5"}},
                {"type": "assistant", "message": "model"},
                {"type": "assistant", "message": {"model": ["claude-haiku-5"]}},
                {"type": "assistant", "message": {"model": ""}},
                ["assistant", "model"], "{not json \"model\"", "")
        self.assertEqual(self.models(*rows), ("claude-opus-5-5", ["claude-opus-5-5"]))

    def test_a_transcript_that_names_no_model_gives_none(self):
        self.assertEqual(self.models(USER, {"type": "assistant", "message": {"id": "m"}}),
                         (None, []))
        self.assertEqual(self.models(), (None, []))

    def test_a_missing_or_unreadable_transcript_gives_none(self):
        for path in (None, "", 7, ["x"], str(self.tmp / "missing.jsonl"), str(self.tmp),
                     "\x00bad"):
            with self.subTest(path=path):
                self.assertEqual(session_records.transcript_models(path), (None, []))
        write_transcript(self.path, assistant("claude-opus-5-5"))
        self.path.chmod(0)
        self.addCleanup(self.path.chmod, 0o600)
        if os.access(self.path, os.R_OK):
            self.skipTest("this user reads a file without read permission (root)")
        self.assertEqual(session_records.transcript_models(str(self.path)), (None, []))

    def test_a_fifo_where_the_transcript_should_be_does_not_block(self):
        os.mkfifo(self.path)
        self.assertEqual(bounded_call(self, "transcript_models", str(self.path)), [None, []])

    def test_only_the_tail_of_a_large_transcript_is_read(self):
        # The bound: a model used only before the last TRANSCRIPT_TAIL_BYTES is not seen, and
        # the row the window cuts is dropped, never read as a whole row.
        padding = {"type": "user", "message": {"role": "user", "content": "x" * 600}}
        write_transcript(self.path, assistant("claude-haiku-5"), padding, padding,
                         assistant("claude-opus-5-5"))
        with mock.patch.object(session_records, "TRANSCRIPT_TAIL_BYTES", 700):
            self.assertEqual(session_records.transcript_models(str(self.path)),
                             ("claude-opus-5-5", ["claude-opus-5-5"]))
        self.assertEqual(session_records.transcript_models(str(self.path)),
                         ("claude-opus-5-5", ["claude-haiku-5", "claude-opus-5-5"]))
        self.assertEqual(session_records.TRANSCRIPT_TAIL_BYTES, 4 * 1024 * 1024)

    def test_a_tail_that_holds_no_whole_row_gives_none(self):
        write_transcript(self.path, assistant("claude-opus-5-5", padding="x" * 2000))
        with mock.patch.object(session_records, "TRANSCRIPT_TAIL_BYTES", 500):
            self.assertEqual(session_records.transcript_models(str(self.path)), (None, []))

    def test_a_model_name_is_bounded_and_its_control_characters_escaped(self):
        model, models = self.models(assistant("m\x1b[31m" + "x" * 300))
        self.assertTrue(model.startswith("m\\x1b[31mx"))
        self.assertLess(len(model), 200)
        self.assertEqual(models, [model])

    def test_the_distinct_models_are_capped(self):
        rows = [assistant(f"model-{n}") for n in range(40)]
        model, models = self.models(*rows)
        self.assertEqual(model, "model-39")
        self.assertEqual(len(models), session_records.MODELS_LIMIT)
        self.assertEqual(models[0], "model-0")

    def test_an_unexpected_error_gives_none(self):
        write_transcript(self.path, assistant("claude-opus-5-5"))
        with mock.patch.object(session_records.json, "loads", side_effect=RuntimeError("boom")):
            self.assertEqual(session_records.transcript_models(str(self.path)), (None, []))


class ModelRecordTest(unittest.TestCase):
    """A stop record carries the model the caller read, and none when there is none."""

    def setUp(self):
        patcher = mock.patch.dict(os.environ)
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop(session_records.ENV_FILE, None)
        self.checkout = Checkout(self)

    def test_a_stop_record_carries_the_model_and_the_models(self):
        session_records.record_session(self.checkout.root, {}, "stop", agent_type="reviewer",
                                       agent_id="a2", outcome="stopped",
                                       model="claude-opus-5-5",
                                       models=["claude-sonnet-5", "claude-opus-5-5"])
        [stop] = self.checkout.records()
        self.assertEqual((stop["model"], stop["models"]),
                         ("claude-opus-5-5", ["claude-sonnet-5", "claude-opus-5-5"]))

    def test_a_stop_without_a_model_is_recorded_as_before(self):
        session_records.record_session(self.checkout.root, {}, "stop", agent_type="reviewer",
                                       agent_id="a2", outcome="stopped")
        session_records.record_session(self.checkout.root, {}, "start", agent_type="reviewer",
                                       agent_id="a2", model="claude-opus-5-5")
        stop, start = self.checkout.records()
        self.assertEqual(set(stop), {"record", "v", "time", "runtime", "agent_type", "agent_id",
                                     "branch", "event", "outcome", "blocked_by", "transcript",
                                     "worktree", "head"})
        self.assertNotIn("model", start)


class StopHookModelTest(unittest.TestCase):
    """The stop hook reads the model for its record and answers as it did (#1173 AC1): the
    exit code and the output never depend on the transcript."""

    AGENT = {"hook_event_name": "SubagentStop", "agent_type": "implementer", "agent_id": "a1",
             "stop_hook_active": False}

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.tmp)
        self.root = self.tmp / "checkout"
        self.root.mkdir()
        env = dict(os.environ, **QUIET_GIT)
        for args in (("init", "-q"), ("commit", "-q", "--allow-empty", "-m", "init")):
            subprocess.run(GIT + list(args), cwd=self.root, env=env, check=True,
                           capture_output=True)
        self.file = self.tmp / "records.jsonl"
        self.transcript = self.tmp / "agent-a1.jsonl"
        self.env = {k: v for k, v in os.environ.items() if k != "CLAUDE_PROJECT_DIR"}
        self.env[session_records.ENV_FILE] = str(self.file)

    def stop(self, transcript):
        payload = dict(self.AGENT, cwd=str(self.root), agent_transcript_path=transcript)
        result = subprocess.run([sys.executable, str(POLICY_DIR / "gate_on_stop.py")],
                                input=json.dumps(payload), cwd=self.root, env=self.env,
                                capture_output=True, text=True, timeout=60)
        records = [json.loads(line) for line in self.file.read_text().splitlines()]
        self.file.unlink()
        return (result.returncode, result.stdout, result.stderr), records[-1]

    def transcripts_without_a_model(self):
        """Each way a transcript gives no model: (name, path)."""
        malformed = self.tmp / "malformed.jsonl"
        malformed.write_text("{not json\n\x00\xff \"model\"\n", encoding="utf-8",
                             errors="replace")
        silent = write_transcript(self.tmp / "silent.jsonl", USER,
                                  {"type": "assistant", "message": {"id": "m"}})
        return (("missing", str(self.tmp / "missing.jsonl")), ("absent", None),
                ("directory", str(self.tmp)), ("malformed", str(malformed)),
                ("names none", str(silent)))

    def test_a_fifo_where_the_transcript_should_be_does_not_hold_the_record(self):
        # Under stop_hook_active the deny-redo check, which opens the transcript itself, is
        # skipped, so the model read is the only reader: it must not wait for a writer.
        fifo = self.tmp / "fifo.jsonl"
        os.mkfifo(fifo)
        write_transcript(self.transcript, assistant("claude-opus-5-5"))
        self.AGENT = dict(self.AGENT, stop_hook_active=True)
        expected, _ = self.stop(str(self.transcript))
        answer, record = self.stop(str(fifo))
        self.assertEqual(answer, expected)
        self.assertEqual(record["outcome"], "stopped")
        self.assertNotIn("model", record)

    def test_a_stop_records_the_model_its_transcript_names(self):
        write_transcript(self.transcript, USER, assistant("claude-sonnet-5"),
                         assistant("claude-opus-5-5"))
        answer, record = self.stop(str(self.transcript))
        self.assertEqual(answer, (0, "", ""))
        self.assertEqual((record["event"], record["outcome"], record["model"],
                          record["models"], record["transcript"]),
                         ("stop", "stopped", "claude-opus-5-5",
                          ["claude-sonnet-5", "claude-opus-5-5"], str(self.transcript)))

    def test_a_transcript_without_a_model_gives_the_same_answer_and_a_record_without_one(self):
        write_transcript(self.transcript, assistant("claude-opus-5-5"))
        expected, _ = self.stop(str(self.transcript))
        for name, path in self.transcripts_without_a_model():
            with self.subTest(transcript=name):
                answer, record = self.stop(path)
                self.assertEqual(answer, expected)
                self.assertEqual((record["event"], record["outcome"]), ("stop", "stopped"))
                self.assertNotIn("model", record)
                self.assertNotIn("models", record)

    def test_a_blocked_stop_is_blocked_the_same_with_and_without_a_model(self):
        # A dirty tree and a failing gate: exit 2 and the gate's message, whatever is read.
        (self.root / ".agents").mkdir()
        (self.root / ".agents" / "config.json").write_text(
            json.dumps({"lint_command": "exit 3"}))
        write_transcript(self.transcript, assistant("claude-opus-5-5"))
        expected, record = self.stop(str(self.transcript))
        self.assertEqual(expected[0], 2)
        self.assertIn("Stop gate: `lint_command`", expected[2])
        self.assertEqual((record["outcome"], record["model"]), ("blocked", "claude-opus-5-5"))
        for name, path in self.transcripts_without_a_model():
            with self.subTest(transcript=name):
                answer, record = self.stop(path)
                self.assertEqual(answer, expected)
                self.assertEqual(record["outcome"], "blocked")
                self.assertNotIn("model", record)


if __name__ == "__main__":
    unittest.main()
