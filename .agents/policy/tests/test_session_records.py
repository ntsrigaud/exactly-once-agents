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

import gate_on_stop  # noqa: E402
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


class GitPointerTest(unittest.TestCase):
    """`_git_dirs` reads a `.git` file as git does or stricter (#1757): only `gitdir: `, the
    path verbatim, then at most one `\\n` or `\\r\\n`, as integrity._named does."""

    def setUp(self):
        self.checkout = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.checkout)
        self.git_dir = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.git_dir)

    def dirs(self, data):
        (self.checkout / ".git").write_bytes(data)
        return session_records._git_dirs(self.checkout)

    def test_a_strict_pointer_names_its_directory(self):
        for ending in (b"", b"\n", b"\r\n"):
            with self.subTest(ending=ending):
                self.assertEqual(self.dirs(b"gitdir: " + bytes(self.git_dir) + ending),
                                 (self.git_dir, self.git_dir))

    def test_a_relative_strict_pointer_names_its_directory_from_the_file(self):
        (self.checkout / "repo").mkdir()
        self.assertEqual(self.dirs(b"gitdir: repo\n"),
                         (self.checkout / "repo", self.checkout / "repo"))

    def test_a_loose_pointer_names_no_directory(self):
        path = bytes(self.git_dir)
        for data in (b"gitdir:" + path + b"\n",            # no space after the colon
                     b"gitdir:  " + path + b"\n",          # a leading space
                     b"gitdir: " + path + b" \n",          # a trailing space
                     b"gitdir: " + path + b"\t\n",         # a tab
                     b"gitdir: \t" + path + b"\n",         # a leading tab
                     b"gitdir: " + path + b"\x01\n",       # a control character
                     b"gitdir: " + path + b"\x00\n",       # a NUL byte
                     b"gitdir: " + path + b"\n\n",         # a second line ending
                     b"gitdir: \n"):                       # no path
            with self.subTest(data=data):
                self.assertIsNone(self.dirs(data))

    def common(self, data):
        """`_git_dirs` of a strict `.git` file whose git directory holds `commondir` = `data`."""
        common = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, common)
        (self.git_dir / "commondir").write_bytes(data.replace(b"<common>", bytes(common)))
        return common, self.dirs(b"gitdir: " + bytes(self.git_dir) + b"\n")

    def test_a_strict_commondir_names_the_common_directory(self):
        for ending in (b"", b"\n", b"\r\n"):
            with self.subTest(ending=ending):
                common, dirs = self.common(b"<common>" + ending)
                self.assertEqual(dirs, (self.git_dir, common))

    def test_a_relative_strict_commondir_names_its_directory_from_the_git_dir(self):
        (self.git_dir / "common").mkdir()
        (self.git_dir / "commondir").write_bytes(b"common\n")
        self.assertEqual(self.dirs(b"gitdir: " + bytes(self.git_dir) + b"\n"),
                         (self.git_dir, self.git_dir / "common"))

    def test_a_loose_commondir_names_no_directory(self):
        # The strict form of the `.git` file holds for `commondir` too (#1757): git trims only
        # trailing CR and LF, so a reader that strips whitespace reads another directory.
        for data in (b" <common>\n",              # a leading space
                     b"<common> \n",              # a trailing space
                     b"<common>\t\n",             # a tab
                     b"<common>\x01\n",           # a control character
                     b"<common>\x00\n",           # a NUL byte
                     b"<common>\n\n",             # a second line ending
                     b"\n",                       # no path
                     b""):                        # an empty file
            with self.subTest(data=data):
                self.assertIsNone(self.common(data)[1])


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


class StatedFormRecordTest(unittest.TestCase):
    """#1656 AC2: `record_stated_form` is the public writer of a `stated_form` record, the one
    run a stated-form deny allows, so the records tell it from a `deny_redo`."""

    setUp = DenyRedoRecordTest.setUp
    records = DenyRedoRecordTest.records

    def test_the_record_names_the_deny_and_the_run(self):
        self.assertTrue(session_records.record_stated_form(
            self.checkout.worktree, {}, "a; gh pr edit 3 --body-file b.md", "Stated form.",
            "Bash", run="gh pr edit 3 --body-file /x/b.md", transcript="/t/a1.jsonl",
            agent_type="implementer", agent_id="a1", runtime="claude"))
        [record] = self.records()
        self.assertEqual({k: record[k] for k in ("record", "command", "reason", "tool", "run",
                                                 "transcript", "agent_type", "agent_id",
                                                 "runtime", "branch")},
                         {"record": "stated_form", "command": "a; gh pr edit 3 --body-file b.md",
                          "reason": "Stated form.", "tool": "Bash",
                          "run": "gh pr edit 3 --body-file /x/b.md",
                          "transcript": "/t/a1.jsonl", "agent_type": "implementer",
                          "agent_id": "a1", "runtime": "claude", "branch": "feat/ticket-7.2-y"})
        self.assertEqual(record["v"], session_records.FORMAT)
        for name in ("route", "redo", "path"):
            with self.subTest(absent=name):
                self.assertNotIn(name, record)

    def test_each_text_is_bounded(self):
        session_records.record_stated_form(self.checkout.root, {}, "c" * 400, "r" * 400,
                                           "Bash", run="g" * 400)
        [record] = self.records()
        for name, limit in (("command", session_records.COMMAND_LIMIT),
                            ("reason", session_records.REASON_LIMIT),
                            ("run", session_records.COMMAND_LIMIT)):
            with self.subTest(field=name):
                self.assertTrue(record[name].endswith(f"... [{400 - limit} more]"))

    def test_the_config_switch_and_an_error_write_nothing(self):
        self.assertFalse(session_records.record_stated_form(
            self.checkout.root, {"agent_records": False}, "c", "r", "Bash", run="g"))
        with mock.patch.object(session_records, "branch_of", side_effect=RuntimeError("boom")):
            self.assertFalse(session_records.record_stated_form(
                self.checkout.root, {}, "c", "r", "Bash", run="g"))
        self.assertEqual(self.records(), [])

    def test_the_module_lists_the_record_kind(self):
        self.assertIn("stated_form:", session_records.__doc__)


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
                                     "worktree", "head", "work_branch", "work_branch_from"})
        self.assertNotIn("model", start)


USAGE_FIELDS = ("input_tokens", "output_tokens", "cache_creation_input_tokens",
                "cache_read_input_tokens")


def usage(input_tokens, output_tokens, cache_creation, cache_read):
    """A `message.usage` object as Claude Code writes it, with fields the record ignores."""
    return {"input_tokens": input_tokens, "output_tokens": output_tokens,
            "cache_creation_input_tokens": cache_creation,
            "cache_read_input_tokens": cache_read, "service_tier": "standard",
            "server_tool_use": {"web_search_requests": 0}}


def turn(message_id, used=None, rows=3, **extra):
    """The rows of one assistant message: Claude Code writes one row per content block, and
    each repeats the message's id and usage."""
    row = assistant("claude-opus-5-5", **extra)
    row["message"] = dict(row["message"], id=message_id)
    if used is not None:
        row["message"]["usage"] = used
    return [row] * rows


def totals(turns, input_tokens, output_tokens, cache_creation, cache_read):
    return {"turns": turns, "input_tokens": input_tokens, "output_tokens": output_tokens,
            "cache_creation_input_tokens": cache_creation,
            "cache_read_input_tokens": cache_read}


# Three messages of three rows each: a sum over rows would count each three times.
THREE_TURNS = (USER, *turn("msg_1", usage(10, 100, 1000, 0)), USER,
               *turn("msg_2", usage(20, 200, 0, 2000)), USER,
               *turn("msg_3", usage(30, 300, 5, 3000)))
THREE_TOTALS = totals(3, 60, 600, 1005, 5000)
# A Grok Build transcript: one row per assistant message, a `role` and no `type`, no usage.
GROK_ROWS = ({"role": "user", "content": "brief"},
             {"role": "assistant", "content": "working", "tool_calls": []})


class TranscriptUsageTest(unittest.TestCase):
    """Ticket 103.1 AC3 (#965): `transcript_usage(path)` gives a session's assistant turns and
    its token sums, each `message.id` counted once, or None when there is nothing to record."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.path = self.tmp / "agent-a1.jsonl"

    def used(self, *rows):
        return session_records.transcript_usage(str(write_transcript(self.path, *rows)))

    def test_each_message_id_is_counted_once(self):
        self.assertEqual(self.used(*THREE_TURNS), THREE_TOTALS)

    def test_the_fields_are_the_four_token_sums_and_the_turns(self):
        self.assertEqual(session_records.USAGE_FIELDS, USAGE_FIELDS)
        self.assertEqual(set(self.used(*THREE_TURNS)), {"turns", *USAGE_FIELDS})

    def test_an_api_error_row_and_a_row_that_is_no_assistant_message_are_skipped(self):
        rows = (*turn("msg_1", usage(10, 100, 1000, 0)),
                *turn("msg_err", usage(7, 7, 7, 7), rows=1, isApiErrorMessage=True),
                {"type": "user", "message": {"id": "msg_u", "role": "user",
                                             "usage": usage(9, 9, 9, 9)}},
                {"role": "assistant", "message": {"id": "msg_g", "usage": usage(5, 5, 5, 5)}},
                {"type": "assistant", "message": "usage"},
                ["assistant", "usage"], "{not json \"assistant\"", "")
        self.assertEqual(self.used(*rows), totals(1, 10, 100, 1000, 0))

    def test_a_message_without_usage_is_a_turn_that_adds_no_tokens(self):
        self.assertEqual(self.used(*turn("msg_1", usage(10, 100, 1000, 0)), *turn("msg_2")),
                         totals(2, 10, 100, 1000, 0))

    def test_the_last_usage_a_message_names_is_the_one_counted(self):
        # A message written while it streams: its later rows hold the final counts.
        rows = (*turn("msg_1", usage(10, 1, 0, 0), rows=1),
                *turn("msg_1", usage(10, 250, 0, 0), rows=1), *turn("msg_1", rows=1))
        self.assertEqual(self.used(*rows), totals(1, 10, 250, 0, 0))

    def test_a_count_that_is_no_count_adds_nothing(self):
        for bad in (True, -4, "12", 1.5, None, [3]):
            with self.subTest(value=bad):
                broken = dict(usage(10, 100, 0, 0), output_tokens=bad)
                self.assertEqual(self.used(*turn("msg_1", broken), *turn("msg_2",
                                                                        usage(1, 2, 3, 4))),
                                 totals(2, 11, 2, 3, 4))

    def test_a_message_without_an_id_is_a_turn_of_its_own(self):
        rows = [dict(row, message={k: v for k, v in row["message"].items() if k != "id"})
                for row in turn("msg_1", usage(1, 2, 3, 4), rows=2)]
        self.assertEqual(self.used(*rows), totals(2, 2, 4, 6, 8))
        named = [dict(row, requestId="req_1") for row in rows]
        self.assertEqual(self.used(*named), totals(1, 1, 2, 3, 4))

    def test_a_transcript_without_usage_gives_none(self):
        for name, rows in (("another runtime", GROK_ROWS), ("no usage", turn("msg_1")),
                           ("usage that is no object", turn("msg_1", "usage")),
                           ("no count", turn("msg_1", {"service_tier": "standard"})),
                           ("no assistant row", (USER,)), ("empty", ())):
            with self.subTest(transcript=name):
                self.assertIsNone(self.used(*rows))

    def test_a_missing_or_unreadable_transcript_gives_none(self):
        for path in (None, "", 7, ["x"], str(self.tmp / "missing.jsonl"), str(self.tmp),
                     "\x00bad"):
            with self.subTest(path=path):
                self.assertIsNone(session_records.transcript_usage(path))
        write_transcript(self.path, *THREE_TURNS)
        self.path.chmod(0)
        self.addCleanup(self.path.chmod, 0o600)
        if os.access(self.path, os.R_OK):
            self.skipTest("this user reads a file without read permission (root)")
        self.assertIsNone(session_records.transcript_usage(str(self.path)))

    def test_a_fifo_where_the_transcript_should_be_does_not_block(self):
        os.mkfifo(self.path)
        self.assertIsNone(bounded_call(self, "transcript_usage", str(self.path)))

    def test_the_whole_transcript_is_read_and_not_its_tail(self):
        # A sum needs every message: the tail the model read stops at would lose the first.
        write_transcript(self.path, *THREE_TURNS)
        with mock.patch.object(session_records, "TRANSCRIPT_TAIL_BYTES", 700):
            self.assertEqual(session_records.transcript_usage(str(self.path)), THREE_TOTALS)

    def test_a_transcript_over_the_byte_cap_is_not_read(self):
        # The stated cap: a larger transcript gives no sums, never a part of them.
        self.assertEqual(session_records.TRANSCRIPT_USAGE_BYTES, 64 * 1024 * 1024)
        size = write_transcript(self.path, *THREE_TURNS).stat().st_size
        with mock.patch.object(session_records, "TRANSCRIPT_USAGE_BYTES", size):
            self.assertEqual(session_records.transcript_usage(str(self.path)), THREE_TOTALS)
        with mock.patch.object(session_records, "TRANSCRIPT_USAGE_BYTES", size - 1):
            self.assertIsNone(session_records.transcript_usage(str(self.path)))

    def test_a_transcript_that_grows_past_the_cap_while_read_is_not_summed(self):
        size = write_transcript(self.path, *THREE_TURNS).stat().st_size
        real = os.fstat

        def smaller(fd):
            info = real(fd)
            return os.stat_result((*info[:6], 1, *info[7:])) if info.st_size == size else info

        with mock.patch.object(session_records, "TRANSCRIPT_USAGE_BYTES", size - 1), \
                mock.patch.object(session_records.os, "fstat", smaller):
            self.assertIsNone(session_records.transcript_usage(str(self.path)))

    def test_an_unexpected_error_gives_none(self):
        write_transcript(self.path, *THREE_TURNS)
        with mock.patch.object(session_records.json, "loads", side_effect=RuntimeError("boom")):
            self.assertIsNone(session_records.transcript_usage(str(self.path)))


class UsageRecordTest(unittest.TestCase):
    """A stop record carries the turns and token sums the caller read, and none without."""

    BEFORE = {"record", "v", "time", "runtime", "agent_type", "agent_id", "branch", "event",
              "outcome", "blocked_by", "transcript", "worktree", "head"}
    # Every stop has them since #1879, null when no work branch is named.
    WORK = {"work_branch", "work_branch_from"}

    def setUp(self):
        patcher = mock.patch.dict(os.environ)
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop(session_records.ENV_FILE, None)
        self.checkout = Checkout(self)

    def stop(self, **fields):
        session_records.record_session(self.checkout.root, {}, "stop", agent_type="reviewer",
                                       agent_id="a2", outcome="stopped", **fields)
        return self.checkout.records()[-1]

    def test_a_stop_record_carries_the_turns_and_the_token_sums(self):
        stop = self.stop(usage=THREE_TOTALS)
        self.assertEqual({name: stop[name] for name in THREE_TOTALS}, THREE_TOTALS)
        self.assertEqual(set(stop), self.BEFORE | self.WORK | set(THREE_TOTALS))

    def test_a_stop_without_usage_is_recorded_as_before(self):
        self.assertEqual(set(self.stop()), self.BEFORE | self.WORK)
        self.assertEqual(set(self.stop(usage=None)), self.BEFORE | self.WORK)

    def test_usage_that_is_not_five_counts_is_left_out_whole(self):
        for name, bad in (("a missing field", {"turns": 3, "input_tokens": 1}),
                          ("a negative count", dict(THREE_TOTALS, output_tokens=-1)),
                          ("a bool", dict(THREE_TOTALS, turns=True)),
                          ("text", dict(THREE_TOTALS, input_tokens="60")),
                          ("no object", [3, 60, 600, 1005, 5000]), ("empty", {})):
            with self.subTest(usage=name):
                self.assertEqual(set(self.stop(usage=bad)), self.BEFORE | self.WORK)

    def test_a_start_record_never_carries_usage(self):
        session_records.record_session(self.checkout.root, {}, "start", agent_type="reviewer",
                                       agent_id="a2", usage=THREE_TOTALS)
        self.assertNotIn("turns", self.checkout.records()[-1])


class StopHookCase(unittest.TestCase):
    """A subagent stop run through the hook as a process, with its answer and its record."""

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


class StopHookModelTest(StopHookCase):
    """The stop hook reads the model for its record and answers as it did (#1173 AC1): the
    exit code and the output never depend on the transcript."""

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
        # The only output is the integrity check's skip line of a supervised stop (#1719).
        self.assertEqual(answer[:2], (0, ""))
        self.assertEqual([line for line in answer[2].splitlines()
                          if not line.startswith("Integrity note: (c) and (d) skipped:")], [])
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


class StopHookUsageTest(StopHookCase):
    """Ticket 103.1 AC3 (#965): the stop hook records the session's turns and token sums, and
    its exit code and output never depend on the transcript."""

    def transcripts_without_usage(self):
        """Each way a transcript gives no sums: (name, path)."""
        grok = write_transcript(self.tmp / "grok.jsonl", *GROK_ROWS)
        over = write_transcript(self.tmp / "over.jsonl", *THREE_TURNS)
        # A sparse file one byte past the cap: nothing of it is read.
        os.truncate(over, session_records.TRANSCRIPT_USAGE_BYTES + 1)
        return (*self.transcripts_without_a_model(), ("another runtime", str(grok)),
                ("over the cap", str(over)))

    def assert_no_usage(self, record):
        for name in ("turns", *USAGE_FIELDS):
            self.assertNotIn(name, record)

    def test_a_stop_records_the_turns_and_tokens_with_each_message_counted_once(self):
        write_transcript(self.transcript, *THREE_TURNS)
        answer, record = self.stop(str(self.transcript))
        self.assertEqual(answer[:2], (0, ""))
        self.assertEqual((record["event"], record["outcome"], record["model"]),
                         ("stop", "stopped", "claude-opus-5-5"))
        self.assertEqual({name: record[name] for name in THREE_TOTALS}, THREE_TOTALS)

    def test_a_transcript_without_usage_gives_the_same_answer_and_a_record_without_it(self):
        write_transcript(self.transcript, *THREE_TURNS)
        expected, _ = self.stop(str(self.transcript))
        for name, path in self.transcripts_without_usage():
            with self.subTest(transcript=name):
                answer, record = self.stop(path)
                self.assertEqual(answer, expected)
                self.assertEqual((record["event"], record["outcome"]), ("stop", "stopped"))
                self.assert_no_usage(record)

    def test_a_fifo_where_the_transcript_should_be_does_not_hold_the_record(self):
        fifo = self.tmp / "fifo.jsonl"
        os.mkfifo(fifo)
        write_transcript(self.transcript, *THREE_TURNS)
        self.AGENT = dict(self.AGENT, stop_hook_active=True)
        expected, _ = self.stop(str(self.transcript))
        answer, record = self.stop(str(fifo))
        self.assertEqual(answer, expected)
        self.assertEqual(record["outcome"], "stopped")
        self.assert_no_usage(record)

    def test_a_blocked_stop_is_blocked_the_same_with_and_without_usage(self):
        (self.root / ".agents").mkdir()
        (self.root / ".agents" / "config.json").write_text(
            json.dumps({"lint_command": "exit 3"}))
        write_transcript(self.transcript, *THREE_TURNS)
        expected, record = self.stop(str(self.transcript))
        self.assertEqual(expected[0], 2)
        self.assertEqual((record["outcome"], record["turns"], record["output_tokens"]),
                         ("blocked", 3, 600))
        for name, path in self.transcripts_without_usage():
            with self.subTest(transcript=name):
                answer, record = self.stop(path)
                self.assertEqual(answer, expected)
                self.assertEqual(record["outcome"], "blocked")
                self.assert_no_usage(record)

    def test_a_usage_read_that_raises_still_leaves_the_record(self):
        write_transcript(self.transcript, *THREE_TURNS)
        payload = dict(self.AGENT, cwd=str(self.root),
                       agent_transcript_path=str(self.transcript))
        for error in (RuntimeError("boom"), KeyboardInterrupt(), SystemExit(3)):
            with self.subTest(error=type(error).__name__), \
                    mock.patch.dict(os.environ, {session_records.ENV_FILE: str(self.file)}), \
                    mock.patch.object(session_records, "transcript_usage", side_effect=error):
                gate_on_stop.record(payload, self.root, {}, "stop")
                [record] = [json.loads(line) for line in self.file.read_text().splitlines()]
                self.file.unlink()
                self.assertEqual((record["outcome"], record["model"]),
                                 ("stopped", "claude-opus-5-5"))
                self.assert_no_usage(record)


class SectionReadRecordTest(unittest.TestCase):
    """#1829 AC1 to AC3: `record_section_read` is the public writer of a `section_read`
    record, one per skill file a session read, into a scratch records file (ENV_FILE)."""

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

    def test_a_reference_section_is_recorded_with_its_number_and_reader(self):
        self.assertTrue(session_records.record_section_read(
            self.checkout.worktree, {}, "agent-delivery", 2, "read",
            file="references/2-roles.md", tree=".claude", session="s-1",
            agent_type="implementer", agent_id="a1", runtime="claude"))
        [record] = self.records()
        self.assertEqual({k: record[k] for k in ("record", "skill", "section", "file", "how",
                                                 "tree", "session", "agent_type", "agent_id",
                                                 "runtime", "branch")},
                         {"record": "section_read", "skill": "agent-delivery", "section": 2,
                          "file": "references/2-roles.md", "how": "read", "tree": ".claude",
                          "session": "s-1", "agent_type": "implementer", "agent_id": "a1",
                          "runtime": "claude", "branch": "feat/ticket-7.2-y"})
        self.assertEqual(record["v"], session_records.FORMAT)
        self.assertIn("time", record)

    def test_a_skill_file_of_the_main_session_has_a_null_section_and_agent(self):
        self.assertTrue(session_records.record_section_read(
            self.checkout.root, {}, "tdd-discipline", None, "skill", file="SKILL.md"))
        [record] = self.records()
        self.assertEqual((record["skill"], record["section"], record["how"], record["file"]),
                         ("tdd-discipline", None, "skill", "SKILL.md"))
        self.assertEqual((record["agent_type"], record["agent_id"], record["session"],
                          record["tree"], record["branch"]),
                         (None, None, None, None, "feat/sprint-7-x"))

    def test_a_section_that_is_no_count_is_recorded_as_null(self):
        for section in ("2", -1, True, 2.0):
            with self.subTest(section=section):
                session_records.record_section_read(self.checkout.root, {}, "s", section, "read")
                self.assertIsNone(self.records()[-1]["section"])

    def test_each_text_is_bounded(self):
        session_records.record_section_read(
            self.checkout.root, {}, "s" * 400, 1, "h" * 400, file="f" * 400, tree="t" * 400,
            session="i" * 400)
        [record] = self.records()
        for name in ("skill", "how", "file", "tree", "session"):
            with self.subTest(field=name):
                self.assertTrue(record[name].endswith(
                    f"... [{400 - session_records.SECTION_TEXT_LIMIT} more]"))
        self.assertLess(len(json.dumps(record)), 1024)

    def test_a_read_without_a_skill_name_writes_nothing(self):
        for skill in (None, "", 3):
            with self.subTest(skill=skill):
                self.assertFalse(session_records.record_section_read(
                    self.checkout.root, {}, skill, 1, "read"))
        self.assertEqual(self.records(), [])

    def test_the_config_switch_and_an_error_write_nothing(self):
        self.assertFalse(session_records.record_section_read(
            self.checkout.root, {"agent_records": False}, "s", 1, "read"))
        with mock.patch.object(session_records, "branch_of", side_effect=RuntimeError("boom")):
            self.assertFalse(session_records.record_section_read(
                self.checkout.root, {}, "s", 1, "read"))
        self.assertEqual(self.records(), [])


class WorkTree:
    """A main checkout on `dev` and a linked worktree `.claude/worktrees/agent-1` on the
    branch `worktree-agent-1`, as Claude Code creates one (#1879); `switch` then detaches it
    with the command the role definitions give. Its remote-tracking refs are written with
    `git update-ref`: no remote exists, so nothing here can reach a network. `stop` runs the
    stop hook's `record` in the worktree."""

    PAYLOAD = {"hook_event_name": "SubagentStop", "agent_type": "implementer",
               "agent_id": "a1", "stop_hook_active": False}

    def __init__(self, case):
        self.root = Path(tempfile.mkdtemp()).resolve()
        case.addCleanup(shutil.rmtree, self.root)
        state = Path(tempfile.mkdtemp()).resolve()
        case.addCleanup(shutil.rmtree, state)
        self.file = state / "records.jsonl"
        self.env = dict(os.environ, **QUIET_GIT)
        self.git("init", "-q", "-b", "dev")
        self.git("commit", "-q", "--allow-empty", "-m", "init")
        self.base = self.git("rev-parse", "HEAD")
        self.worktree = self.root / ".claude" / "worktrees" / "agent-1"
        self.git("worktree", "add", "-q", "-b", "worktree-agent-1", str(self.worktree))

    def new_commit(self):
        """A new commit on `dev` in the main checkout, which the worktree does not hold."""
        self.git("commit", "-q", "--allow-empty", "-m", "later")
        return self.git("rev-parse", "HEAD")

    def detach(self):
        """Detach the worktree at its own HEAD, as a session that names no branch."""
        self.git("switch", "-q", "--detach", cwd=self.worktree)

    def git(self, *args, cwd=None):
        return subprocess.run(GIT + list(args), cwd=cwd or self.root, env=self.env, check=True,
                              capture_output=True, text=True).stdout.strip()

    def remote(self, *names, at=None, remote="origin"):
        """Point `refs/remotes/<remote>/<name>` at `at` (the first commit by default)."""
        for name in names:
            self.git("update-ref", f"refs/remotes/{remote}/{name}", at or self.base)

    def switch(self, name):
        """`git switch --detach origin/<name>` in the worktree, as a detached round starts."""
        self.git("switch", "-q", "--detach", f"origin/{name}", cwd=self.worktree)

    def commit(self):
        self.git("commit", "-q", "--allow-empty", "-m", "work", cwd=self.worktree)
        return self.git("rev-parse", "HEAD", cwd=self.worktree)

    def stop(self, git=True):
        payload = dict(self.PAYLOAD, cwd=str(self.worktree))
        with mock.patch.dict(os.environ, {session_records.ENV_FILE: str(self.file)}):
            gate_on_stop.record(payload, self.worktree, {}, "stop", git=git)
        records = [json.loads(line) for line in self.file.read_text().splitlines()]
        self.file.unlink()
        return records[-1]

    def work(self, git=True):
        """(work_branch, work_branch_from) of a stop record, "absent" for a missing field."""
        record = self.stop(git=git)
        return record.get("work_branch", "absent"), record.get("work_branch_from", "absent")


# The git subcommands that reach a remote: the stop hook runs none for the work branch.
NETWORK_GIT = {"fetch", "ls-remote", "pull", "push", "remote", "clone", "submodule"}


class WorkBranchTipTest(unittest.TestCase):
    """#1879 AC1: a stop on a detached HEAD that is the tip of exactly one remote-tracking
    ticket branch records that branch, without the remote's name, as `work_branch`, with
    `work_branch_from` "tip", and starts no network command for it; a stop on a checked-out
    ticket, sprint or changelog branch records that branch ("branch")."""

    def setUp(self):
        self.tree = WorkTree(self)

    def test_a_detached_head_at_one_ticket_tip_records_that_ticket(self):
        self.tree.remote("feat/ticket-7.2-y", "feat/sprint-7-x", "dev")
        self.tree.detach()
        record = self.tree.stop()
        self.assertIsNone(record["branch"])
        self.assertEqual((record["work_branch"], record["work_branch_from"]),
                         ("feat/ticket-7.2-y", "tip"))

    def test_a_lettered_sprint_and_a_split_ticket_are_ticket_branches(self):
        for name in ("feat/ticket-104b.1-session-ticket-key", "fix/ticket-104c.3b-split",
                     "test/ticket-12.4c-x"):
            with self.subTest(branch=name):
                tree = WorkTree(self)
                tree.remote(name, "feat/sprint-104b-session-ticket-key")
                self.assertEqual(tree.work(), (name, "tip"))

    def test_the_remote_name_is_dropped_whatever_the_remote(self):
        # The same ticket under two remotes is one branch, not two.
        self.tree.remote("feat/ticket-7.2-y", remote="upstream")
        self.assertEqual(self.tree.work(), ("feat/ticket-7.2-y", "tip"))
        self.tree.remote("feat/ticket-7.2-y")
        self.assertEqual(self.tree.work(), ("feat/ticket-7.2-y", "tip"))

    def test_a_checked_out_ticket_sprint_or_changelog_branch_is_the_work_branch(self):
        for name in ("feat/ticket-7.2-y", "feat/sprint-104b-session-ticket-key",
                     "docs/sprint-104c-changelog"):
            with self.subTest(branch=name):
                tree = WorkTree(self)
                tree.remote("feat/ticket-9.9-other")  # another ticket's tip at the same commit
                tree.git("switch", "-q", "-c", name, cwd=tree.worktree)
                record = tree.stop()
                self.assertEqual((record["branch"], record["work_branch"],
                                  record["work_branch_from"]), (name, name, "branch"))

    def test_another_checked_out_branch_is_read_as_a_detached_head(self):
        self.tree.remote("feat/ticket-7.2-y")
        record = self.tree.stop()  # still on the runtime's `worktree-agent-1`
        self.assertEqual((record["branch"], record["work_branch"], record["work_branch_from"]),
                         ("worktree-agent-1", "feat/ticket-7.2-y", "tip"))

    def test_no_network_command_runs_for_the_work_branch(self):
        self.tree.remote("feat/ticket-7.2-y")
        with mock.patch.object(subprocess, "run", wraps=subprocess.run) as run:
            record = self.tree.stop()
        self.assertEqual(record["work_branch"], "feat/ticket-7.2-y")
        commands = [list(call.args[0]) for call in run.call_args_list]
        self.assertEqual([command for command in commands if NETWORK_GIT & set(command)], [])


class WorkBranchCheckoutTest(unittest.TestCase):
    """#1879 AC2: a detached HEAD at the tip of no ticket branch, or of more than one, takes
    the newest target of its own HEAD reflog that names a remote-tracking ticket, sprint or
    changelog branch ("checkout"); without one, the one sprint or changelog branch whose tip
    is HEAD ("tip"); else both fields are null. Only a name of those shapes is recorded."""

    def setUp(self):
        self.tree = WorkTree(self)

    def test_the_tip_of_two_ticket_branches_takes_the_branch_the_checkout_named(self):
        # At the start of a wave the Lead pushes every ticket branch at the sprint tip.
        self.tree.remote("feat/ticket-7.2-y", "feat/ticket-7.3-z", "feat/sprint-7-x")
        self.tree.switch("feat/ticket-7.3-z")
        self.assertEqual(self.tree.work(), ("feat/ticket-7.3-z", "checkout"))

    def test_unpushed_commits_take_the_branch_the_checkout_named(self):
        self.tree.remote("feat/ticket-7.2-y")
        self.tree.switch("feat/ticket-7.2-y")
        self.tree.commit()
        self.assertEqual(self.tree.work(), ("feat/ticket-7.2-y", "checkout"))

    def test_the_newest_checkout_that_names_such_a_branch_decides(self):
        self.tree.remote("feat/ticket-7.2-y")
        self.tree.remote("feat/ticket-7.3-z", at=self.tree.new_commit())
        self.tree.remote("dev", at=self.tree.new_commit())
        self.tree.switch("feat/ticket-7.2-y")
        self.tree.switch("feat/ticket-7.3-z")
        self.tree.switch("dev")  # names no ticket, sprint or changelog branch
        self.tree.commit()
        self.assertEqual(self.tree.work(), ("feat/ticket-7.3-z", "checkout"))

    def test_a_detached_switch_to_the_same_commit_names_nothing(self):
        # git writes no reflog entry for a detached HEAD that does not move (git 2.43): a
        # session already detached at the tip of two ticket branches names neither.
        self.tree.remote("feat/ticket-7.2-y", "feat/ticket-7.3-z")
        self.tree.detach()
        self.tree.switch("feat/ticket-7.3-z")
        self.assertEqual(self.tree.work(), (None, None))

    def test_a_checkout_of_a_sprint_or_changelog_branch_is_named(self):
        for name in ("feat/sprint-104c-git-directory-writes", "docs/sprint-104c-changelog"):
            with self.subTest(branch=name):
                tree = WorkTree(self)
                tree.remote(name)
                tree.switch(name)
                tree.commit()
                self.assertEqual(tree.work(), (name, "checkout"))

    def test_without_such_a_checkout_the_one_sprint_or_changelog_tip_is_named(self):
        for names, expected in (
                (("feat/sprint-7-x", "dev"), "feat/sprint-7-x"),
                (("docs/sprint-7-changelog",), "docs/sprint-7-changelog"),
                (("feat/ticket-7.2-y", "feat/ticket-7.3-z", "feat/sprint-7-x"),
                 "feat/sprint-7-x")):
            with self.subTest(tips=names):
                tree = WorkTree(self)
                tree.remote(*names)
                self.assertEqual(tree.work(), (expected, "tip"))

    def test_without_either_fact_both_fields_are_null(self):
        for names in ((), ("dev", "main"), ("feat/ticket-7.2-y", "feat/ticket-7.3-z"),
                      ("feat/sprint-7-x", "docs/sprint-7-changelog"),
                      ("docs/sprint-7-changelog-2", "feat/ticket-7-y")):
            with self.subTest(tips=names):
                tree = WorkTree(self)
                tree.remote(*names)
                self.assertEqual(tree.work(), (None, None))

    def test_a_checkout_of_a_local_branch_names_no_remote_tracking_branch(self):
        self.tree.git("branch", "feat/ticket-7.4-local")
        self.tree.git("switch", "-q", "--detach", "feat/ticket-7.4-local", cwd=self.tree.worktree)
        self.tree.commit()
        self.assertEqual(self.tree.work(), (None, None))

    def test_only_a_ticket_sprint_or_changelog_name_is_a_work_branch(self):
        for name in ("feat/ticket-7.2-y", "fix/ticket-104c.3b-split", "feat/sprint-104b-key",
                     "docs/sprint-104c-changelog"):
            with self.subTest(name=name):
                self.assertTrue(session_records.work_branch_shape(name))
        for name in (None, "", 7, "dev", "main", "feat/ticket-7-y", "feat/sprint-7",
                     "docs/sprint-7-changelog-2", "fix/sprint-7-x", "feat/ticket-7.2-y\n",
                     "origin/feat/ticket-7.2-y", "feat/ticket-7.2-y z", "worktree-agent-1"):
            with self.subTest(name=name):
                self.assertFalse(session_records.work_branch_shape(name))


class WorkBranchRecordTest(unittest.TestCase):
    """#1879 AC2: `record_session` writes only a work branch of the three shapes, with one of
    the three words, bounded like the record's other texts."""

    def setUp(self):
        patcher = mock.patch.dict(os.environ)
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop(session_records.ENV_FILE, None)
        self.checkout = Checkout(self)

    def stop(self, **fields):
        session_records.record_session(self.checkout.root, {}, "stop", agent_type="reviewer",
                                       agent_id="a2", outcome="stopped", **fields)
        record = self.checkout.records()[-1]
        return record["work_branch"], record["work_branch_from"]

    def test_a_work_branch_is_recorded_with_its_source(self):
        for source in ("branch", "tip", "checkout"):
            with self.subTest(source=source):
                self.assertEqual(self.stop(work_branch="feat/ticket-7.2-y",
                                           work_branch_from=source),
                                 ("feat/ticket-7.2-y", source))

    def test_another_name_or_source_records_both_fields_null(self):
        for name, source in (("dev", "tip"), ("feat/ticket-7.2-y\x1b", "tip"),
                             ("feat/ticket-7.2-y", "guess"), ("feat/ticket-7.2-y", None),
                             (None, "tip"), (["feat/ticket-7.2-y"], "tip")):
            with self.subTest(name=name, source=source):
                self.assertEqual(self.stop(work_branch=name, work_branch_from=source),
                                 (None, None))

    def test_a_long_name_is_bounded(self):
        name = "feat/ticket-7.2-" + "y" * 400
        recorded, source = self.stop(work_branch=name, work_branch_from="tip")
        self.assertEqual((recorded, source),
                         (session_records.bounded(name, session_records.REASON_LIMIT), "tip"))

    def test_a_start_record_has_no_work_branch(self):
        session_records.record_session(self.checkout.root, {}, "start", agent_type="reviewer",
                                       agent_id="a2", work_branch="feat/ticket-7.2-y",
                                       work_branch_from="tip")
        self.assertNotIn("work_branch", self.checkout.records()[-1])


class WorkBranchFailureTest(unittest.TestCase):
    """#1879 AC3: a git command that fails, or a stop blocked before any git command
    (`git=False`), leaves both fields null and the record with every field it had before."""

    BEFORE = UsageRecordTest.BEFORE

    def setUp(self):
        self.tree = WorkTree(self)
        self.tree.remote("feat/ticket-7.2-y")
        self.tree.switch("feat/ticket-7.2-y")
        self.real_run = subprocess.run

    def failing(self, error):
        """subprocess.run, where each git command but `rev-parse` (the head) raises `error`."""
        def run(args, *rest, **options):
            if args and args[0] == "git" and "rev-parse" not in args:
                raise error
            return self.real_run(args, *rest, **options)
        return run

    def test_a_failing_git_command_leaves_both_fields_null(self):
        for error in (subprocess.CalledProcessError(128, ["git"]),
                      subprocess.TimeoutExpired(["git"], 2), OSError("no git"),
                      KeyboardInterrupt()):
            with self.subTest(error=type(error).__name__), \
                    mock.patch.object(subprocess, "run", side_effect=self.failing(error)):
                record = self.tree.stop()
                self.assertEqual((record["work_branch"], record["work_branch_from"]),
                                 (None, None))
                self.assertLessEqual(self.BEFORE, set(record))
                self.assertEqual((record["outcome"], record["head"]),
                                 ("stopped", self.tree.base))

    def test_a_reflog_that_cannot_be_read_leaves_both_fields_null(self):
        # Two ticket tips and a sprint tip: the reflog might name a ticket, so no guess.
        self.tree.remote("feat/ticket-7.3-z", "feat/sprint-7-x")
        real_run = self.real_run

        def run(args, *rest, **options):
            if list(args[:2]) == ["git", "reflog"]:
                raise subprocess.CalledProcessError(128, args)
            return real_run(args, *rest, **options)
        with mock.patch.object(subprocess, "run", side_effect=run):
            self.assertEqual(self.tree.work(), (None, None))
        # With the tip of one ticket, the reflog is not needed and not read.
        self.tree.git("update-ref", "-d", "refs/remotes/origin/feat/ticket-7.3-z")
        with mock.patch.object(subprocess, "run", side_effect=run):
            self.assertEqual(self.tree.work(), ("feat/ticket-7.2-y", "tip"))

    def test_a_raising_work_branch_read_still_leaves_the_record(self):
        for error in (RuntimeError("boom"), KeyboardInterrupt(), SystemExit(3)):
            with self.subTest(error=type(error).__name__), \
                    mock.patch.object(session_records, "work_branch", side_effect=error):
                record = self.tree.stop()
                self.assertEqual((record["work_branch"], record["work_branch_from"]),
                                 (None, None))
                self.assertLessEqual(self.BEFORE, set(record))

    def test_a_stop_blocked_before_any_git_command_runs_none_for_it(self):
        with mock.patch.object(subprocess, "run", wraps=subprocess.run) as run:
            record = self.tree.stop(git=False)
        self.assertEqual(run.call_args_list, [])
        self.assertEqual((record["work_branch"], record["work_branch_from"], record["head"]),
                         (None, None, None))
        self.assertLessEqual(self.BEFORE, set(record))

    def test_each_added_git_command_has_a_short_timeout(self):
        self.tree.remote("feat/ticket-7.3-z")  # two ticket tips: the reflog is read too
        with mock.patch.object(subprocess, "run", wraps=subprocess.run) as run:
            self.assertEqual(self.tree.work(), ("feat/ticket-7.2-y", "checkout"))
        added = [call for call in run.call_args_list
                 if call.args[0][:2] in (["git", "for-each-ref"], ["git", "reflog"])]
        self.assertEqual(sorted(call.args[0][1] for call in added), ["for-each-ref", "reflog"])
        for call in added:
            self.assertLessEqual(call.kwargs["timeout"], 2)


class StopHookWorkBranchTest(StopHookCase):
    """#1879 AC3: the stop hook's exit code and output are the same whether or not a work
    branch is found, for a stop that passes and for one the gate blocks."""

    def git(self, *args):
        subprocess.run(GIT + list(args), cwd=self.root, env=dict(os.environ, **QUIET_GIT),
                       check=True, capture_output=True)

    def answers(self):
        """(answer, record) with a ticket tip at HEAD, then on the same HEAD with neither the
        tip nor a reflog entry naming it."""
        self.git("update-ref", "refs/remotes/origin/feat/ticket-7.2-y", "HEAD")
        self.git("switch", "-q", "--detach", "origin/feat/ticket-7.2-y")
        found = self.stop(None)
        self.git("update-ref", "-d", "refs/remotes/origin/feat/ticket-7.2-y")
        self.git("reflog", "expire", "--expire=now", "--all")
        return found, self.stop(None)

    def test_a_passing_stop_answers_the_same_with_and_without_a_work_branch(self):
        (answer, record), (other, none) = self.answers()
        self.assertEqual(answer[0], 0)
        self.assertEqual(answer, other)
        self.assertEqual((record["work_branch"], record["work_branch_from"]),
                         ("feat/ticket-7.2-y", "tip"))
        self.assertEqual((none["work_branch"], none["work_branch_from"]), (None, None))

    def test_a_blocked_stop_answers_the_same_with_and_without_a_work_branch(self):
        (self.root / ".agents").mkdir()
        (self.root / ".agents" / "config.json").write_text(
            json.dumps({"lint_command": "exit 3"}))
        (answer, record), (other, none) = self.answers()
        self.assertEqual(answer[0], 2)
        self.assertEqual(answer, other)
        self.assertEqual((record["outcome"], record["work_branch"]),
                         ("blocked", "feat/ticket-7.2-y"))
        self.assertEqual((none["outcome"], none["work_branch"]), ("blocked", None))


if __name__ == "__main__":
    unittest.main()
