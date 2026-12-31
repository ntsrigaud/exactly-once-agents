"""Tests for the ignored-output notice of the PostToolUse hook (#1251).

turn_budget.py runs after each of a subagent's tool calls. In the agent's own worktree it also
names, once per file, each gitignored file under docs/tasks/, docs/research/, or docs/drafts/
that the main checkout lacks or holds otherwise, while the agent can still act: the
SubagentStop check of gate_on_stop.py (#581) reaches the agent only after its hand-back has
ended the run. Both read the files with gate_on_stop.unsaved_output.

Run: python3 -m unittest discover -s .agents/policy/tests -p 'test_ignored_output_notice.py'
"""
import io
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
REPO_ROOT = POLICY_DIR.parents[1]
sys.path.insert(0, str(POLICY_DIR))
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import agents_clean  # noqa: E402
import gate_on_stop  # noqa: E402
import session_records  # noqa: E402
import turn_budget  # noqa: E402

AGENT_ID = "a0123456789abcdef"
SESSION = "5ec9f3ef-0000-4000-8000-000000000000"
GIT = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c",
       "commit.gpgsign=false", "-c", "maintenance.auto=false"]


class WorktreeCase(unittest.TestCase):
    """A main checkout that ignores docs/, and an agent's linked worktree of it."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.tmp)
        self.root = self.tmp / "project"
        self.root.mkdir()
        subprocess.run(["git", "init", "-q"], cwd=self.root, check=True)
        (self.root / ".git" / "info").mkdir(exist_ok=True)
        (self.root / ".git" / "info" / "exclude").write_text("docs/\nbuild/\n.claude/\n")
        (self.root / ".agents").mkdir()
        (self.root / ".agents" / "config.json").write_text("{}")
        subprocess.run(GIT + ["add", ".agents/config.json"], cwd=self.root, check=True)
        subprocess.run(GIT + ["commit", "-q", "-m", "init"], cwd=self.root, check=True)
        self.worktree = self.root / ".claude" / "worktrees" / f"agent-{AGENT_ID}"
        subprocess.run(["git", "worktree", "add", "-q", "--detach", str(self.worktree)],
                       cwd=self.root, check=True)
        self.state = self.tmp / "state"
        patcher = mock.patch.dict(os.environ, {
            turn_budget.STATE_ENV: str(self.state),
            session_records.ENV_FILE: str(self.tmp / "records.jsonl")})
        patcher.start()
        self.addCleanup(patcher.stop)

    def put(self, root, name, text="x\n"):
        path = Path(root) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def payload(self, **extra):
        payload = {"hook_event_name": "PostToolUse", "session_id": SESSION,
                   "transcript_path": str(self.tmp / f"{SESSION}.jsonl"),
                   "cwd": str(self.worktree), "agent_id": AGENT_ID, "agent_type": "integrator",
                   "tool_name": "Write", "tool_input": {}, "tool_use_id": "toolu_1_0"}
        payload.update(extra)
        return payload

    def answer(self, **extra):
        return turn_budget.answer(self.payload(**extra), self.root)

    def context(self, **extra):
        answer = self.answer(**extra)
        self.assertIsNotNone(answer, "the hook added no context")
        output = answer["hookSpecificOutput"]
        self.assertEqual(output["hookEventName"], "PostToolUse")
        return output["additionalContext"]

    def markers(self):
        return sorted(os.listdir(self.state)) if self.state.is_dir() else []

    def git_stand_in(self, stand_in):
        """Run `stand_in(real, command, *args, **kwargs)` for each command gate_on_stop runs."""
        real = subprocess.run
        patcher = mock.patch.object(
            gate_on_stop.subprocess, "run",
            side_effect=lambda command, *args, **kwargs: stand_in(real, command, *args, **kwargs))
        patcher.start()
        self.addCleanup(patcher.stop)

    def git_that_hangs(self, seen=None):
        """A git that never answers: it ends only by the timeout its caller gave it. `unbounded`
        lists the commands run without one, which would hang the hook; `seen`, when given,
        takes the markers held at each call."""
        unbounded = []

        def hang(real, command, *args, **kwargs):
            if seen is not None:
                seen.append(self.markers())
            limit = kwargs.get("timeout")
            if not isinstance(limit, (int, float)) or isinstance(limit, bool) or limit <= 0:
                unbounded.append(list(command))
                limit = 0
            raise subprocess.TimeoutExpired(command, limit)

        self.git_stand_in(hang)
        return unbounded


class NoticeTest(WorktreeCase):
    """AC1: once per file, the context names the file and says where its content goes."""

    def test_an_ignored_file_is_named_with_where_to_put_it(self):
        self.put(self.worktree, "docs/drafts/sprint-71-ac-evidence.md")
        line = self.context()
        self.assertIn("docs/drafts/sprint-71-ac-evidence.md", line)
        self.assertIn("hand-back report", line)
        self.assertIn("outside the repository", line)
        self.assertIn("deleted with the worktree", line)

    def test_each_of_the_three_directories_is_read(self):
        names = ["docs/drafts/prs/pr_x.md", "docs/research/report.md", "docs/tasks/plan.md"]
        for name in names:
            self.put(self.worktree, name)
        line = self.context()
        for name in names:
            self.assertIn(name, line)

    def test_a_file_is_named_once(self):
        self.put(self.worktree, "docs/tasks/plan.md")
        self.assertIn("docs/tasks/plan.md", self.context())
        self.assertIsNone(self.answer())
        self.put(self.worktree, "docs/tasks/plan.md", "edited\n")
        self.assertIsNone(self.answer())

    def test_a_later_file_is_named_without_the_earlier_one(self):
        self.put(self.worktree, "docs/tasks/plan.md")
        self.context()
        self.put(self.worktree, "docs/research/report.md")
        line = self.context()
        self.assertIn("docs/research/report.md", line)
        self.assertNotIn("docs/tasks/plan.md", line)
        self.assertIn("1 gitignored file(s)", line)

    def test_a_file_the_main_checkout_holds_otherwise_is_named(self):
        self.put(self.root, "docs/tasks/plan.md", "same\n")
        self.put(self.worktree, "docs/tasks/plan.md", "same\n")
        self.assertIsNone(self.answer())
        self.put(self.worktree, "docs/tasks/plan.md", "changed\n")
        self.assertIn("docs/tasks/plan.md", self.context())

    def test_a_call_from_a_directory_inside_the_worktree_is_read(self):
        self.put(self.worktree, "docs/drafts/a.md")
        (self.worktree / "src" / "deep").mkdir(parents=True)
        self.assertIn("docs/drafts/a.md", self.context(cwd=str(self.worktree / "src" / "deep")))

    def test_it_needs_no_turn_budget(self):
        # No maxTurns for the agent, and the warnings turned off: the notice is still given.
        (self.root / ".agents" / "config.json").write_text(json.dumps({"turn_warnings": False}))
        self.put(self.worktree, "docs/drafts/a.md")
        self.assertIn("docs/drafts/a.md", self.context())

    def test_another_agent_is_told_about_the_same_file(self):
        self.put(self.worktree, "docs/drafts/a.md")
        self.context()
        self.assertIn("docs/drafts/a.md", self.context(agent_id="b0123456789abcdef"))

    def test_the_script_prints_the_context(self):
        self.put(self.worktree, "docs/drafts/a.md")
        result = subprocess.run([sys.executable, str(POLICY_DIR / "turn_budget.py")],
                                input=json.dumps(self.payload()), capture_output=True,
                                text=True, cwd=self.worktree)
        self.assertEqual(result.returncode, 0, result.stderr)
        line = json.loads(result.stdout)["hookSpecificOutput"]["additionalContext"]
        self.assertIn("docs/drafts/a.md", line)

    def test_the_cleanup_removes_the_markers_of_the_agent(self):
        # scripts/agents_clean.py deletes `<agent_id>-<digits>`: a notice marker has that form,
        # and its number is past every turn number, so it never stands for a warning turn.
        self.put(self.worktree, "docs/drafts/a.md")
        self.put(self.worktree, "docs/tasks/plan.md")
        self.context()
        markers = self.markers()
        self.assertEqual(len(markers), 2)
        for name in markers:
            number = name[len(AGENT_ID) + 1:]
            self.assertTrue(name.startswith(AGENT_ID + "-") and number.isdigit(), name)
            self.assertGreaterEqual(int(number), turn_budget.NOTICE_BASE)
        deleted, problem = agents_clean.delete_turn_markers(
            str(self.root), {"path": str(self.worktree)})
        self.assertIsNone(problem)
        self.assertEqual(deleted, markers)
        self.assertEqual(self.markers(), [])

    def test_a_file_name_that_is_not_utf8_is_named_in_printable_text(self):
        drafts = self.worktree / "docs" / "drafts"
        drafts.mkdir(parents=True)
        try:
            with open(os.fsencode(str(drafts)) + b"/caf\xe9.md", "wb") as handle:
                handle.write(b"x\n")
        except OSError as exc:
            self.skipTest(f"the file system takes no name that is not UTF-8: {exc!r}")
        result = subprocess.run([sys.executable, str(POLICY_DIR / "turn_budget.py")],
                                input=json.dumps(self.payload()).encode(), capture_output=True,
                                cwd=self.worktree)
        self.assertEqual((result.returncode, result.stderr), (0, b""))
        line = json.loads(result.stdout.decode("utf-8"))["hookSpecificOutput"]["additionalContext"]
        # The byte git reports is a surrogate in the name; the message escapes it.
        self.assertIn("docs/drafts/caf\\udce9.md", line)
        for part in line.split("\n"):
            self.assertTrue(part.isprintable(), part)
        line.encode("utf-8")
        self.assertEqual(len(self.markers()), 1)
        # In the same process too, and once: the marker of the name is found again.
        self.assertIsNone(self.answer())


class QuietTest(WorktreeCase):
    """AC2: nothing without such a file, in the main session, or when the check raises."""

    def git_calls(self):
        real = subprocess.run
        calls = []

        def run(command, *args, **kwargs):
            calls.append(list(command))
            return real(command, *args, **kwargs)

        patcher = mock.patch.object(gate_on_stop.subprocess, "run", side_effect=run)
        patcher.start()
        self.addCleanup(patcher.stop)
        return calls

    def test_a_worktree_without_such_a_file_adds_nothing_with_one_git_call(self):
        self.put(self.worktree, "build/out.txt")
        self.put(self.worktree, "docs/other/notes.md")
        self.put(self.worktree, "tracked.txt")
        calls = self.git_calls()
        self.assertIsNone(self.answer())
        self.assertEqual([call[1] for call in calls], ["ls-files"])
        self.assertEqual(self.markers(), [])

    def test_the_main_session_adds_nothing_and_runs_no_git(self):
        self.put(self.worktree, "docs/drafts/a.md")
        calls = self.git_calls()
        payload = self.payload()
        del payload["agent_id"], payload["agent_type"]
        self.assertIsNone(turn_budget.answer(payload, self.root))
        self.assertEqual(calls, [])

    def test_a_subagent_in_the_main_checkout_adds_nothing_and_runs_no_git(self):
        self.put(self.root, "docs/drafts/a.md")
        calls = self.git_calls()
        self.assertIsNone(self.answer(cwd=str(self.root)))
        self.assertIsNone(self.answer(cwd=str(self.root / ".agents")))
        self.assertEqual(calls, [])

    def test_a_payload_without_a_usable_cwd_adds_nothing(self):
        self.put(self.worktree, "docs/drafts/a.md")
        for cwd in (None, "", 7, "relative/path", str(self.tmp / "missing"), str(self.tmp)):
            with self.subTest(cwd=cwd):
                self.assertIsNone(self.answer(cwd=cwd))

    def test_another_event_adds_nothing(self):
        self.put(self.worktree, "docs/drafts/a.md")
        self.assertIsNone(self.answer(hook_event_name="PreToolUse"))

    def test_a_check_that_raises_adds_nothing_and_claims_nothing(self):
        self.put(self.worktree, "docs/drafts/a.md")
        with mock.patch.object(gate_on_stop, "unsaved_output", side_effect=RuntimeError("bug")):
            self.assertIsNone(self.answer())
        failed = subprocess.CalledProcessError(128, ["git"])
        with mock.patch.object(gate_on_stop, "git_output", side_effect=failed):
            self.assertIsNone(self.answer())
        self.assertEqual(self.markers(), [])
        # The file is still named once the check works again.
        self.assertIn("docs/drafts/a.md", self.context())

    def test_markers_that_cannot_be_written_add_nothing(self):
        self.put(self.worktree, "docs/drafts/a.md")
        self.state.write_text("a file where the directory should be")
        self.assertIsNone(self.answer())

    def test_the_script_never_blocks_the_call(self):
        self.put(self.worktree, "docs/drafts/a.md")
        script = str(POLICY_DIR / "turn_budget.py")
        env = dict(os.environ, PATH="/nonexistent")  # git cannot be run: the check raises
        for text in (json.dumps(self.payload()), "not json", ""):
            with self.subTest(text=text):
                result = subprocess.run([sys.executable, script], input=text, env=env,
                                        capture_output=True, text=True, cwd=self.worktree)
                self.assertEqual((result.returncode, result.stdout), (0, ""))

    def test_each_git_call_of_the_notice_has_a_timeout_under_the_hook_timeout(self):
        # The hook is killed after 10 s (.claude/settings.json): the two git calls of a notice
        # together must end well before it.
        self.put(self.worktree, "docs/drafts/a.md")
        limits = []

        def run(real, command, *args, **kwargs):
            limits.append((command[1], kwargs.get("timeout")))
            return real(command, *args, **kwargs)

        self.git_stand_in(run)
        self.assertIn("docs/drafts/a.md", self.context())
        self.assertEqual([name for name, _ in limits], ["ls-files", "rev-parse"])
        for name, limit in limits:
            with self.subTest(command=name):
                self.assertIsInstance(limit, (int, float))
                self.assertTrue(0 < limit <= 3, limit)

    def test_a_git_that_times_out_adds_nothing_and_claims_nothing(self):
        self.put(self.worktree, "docs/drafts/a.md")
        unbounded = self.git_that_hangs()
        self.assertIsNone(self.answer())
        self.assertEqual(unbounded, [], "the notice ran git without a timeout")
        self.assertEqual(self.markers(), [])

    def test_the_timeout_states_that_it_ends_git_alone(self):
        # #1345 AC4: the timeout ends and reaps git, not a process git started (an fsmonitor
        # hook, for example); the limit is stated where the timeout is defined.
        doc = " ".join(gate_on_stop.git_output.__doc__.split())
        self.assertIn("ends git alone, not a process git started", doc)
        self.assertIn("#1345", doc)

    def test_the_script_ends_without_output_when_git_hangs(self):
        self.put(self.worktree, "docs/drafts/a.md")
        fake = self.tmp / "bin"
        fake.mkdir()
        (fake / "git").write_text(f"#!/bin/sh\nexec {shutil.which('sleep')} 15\n")
        (fake / "git").chmod(0o755)
        env = dict(os.environ, PATH=f"{fake}{os.pathsep}{os.environ['PATH']}")
        result = subprocess.run([sys.executable, str(POLICY_DIR / "turn_budget.py")],
                                input=json.dumps(self.payload()), env=env, timeout=8,
                                capture_output=True, text=True, cwd=self.worktree)
        self.assertEqual((result.returncode, result.stdout), (0, ""))
        self.assertEqual(self.markers(), [])


class TurnWarningTest(WorktreeCase):
    """AC2: the turn-budget warning is unchanged, and shares one context with the notice."""

    def setUp(self):
        super().setUp()
        (self.root / ".claude" / "agents").mkdir(parents=True)
        (self.root / ".claude" / "agents" / "integrator.md").write_text(
            "---\nname: integrator\nmaxTurns: 80\n---\n")
        rows = []
        for n in range(1, 41):
            rows.append({"type": "assistant", "message": {
                "id": f"msg_{n}", "role": "assistant",
                "content": [{"type": "tool_use", "id": f"toolu_{n}_0", "name": "Bash"}]}})
        subagents = self.tmp / SESSION / "subagents"
        subagents.mkdir(parents=True)
        (subagents / f"agent-{AGENT_ID}.jsonl").write_text(
            "".join(json.dumps(row) + "\n" for row in rows))

    def test_the_warning_alone_is_the_answer_it_was(self):
        self.assertEqual(self.answer(tool_use_id="toolu_40_0"), turn_budget.warning(40, 80))
        self.assertEqual(self.markers(), [f"{AGENT_ID}-40"])

    def test_a_warning_and_a_notice_due_on_one_call_share_one_context(self):
        self.put(self.worktree, "docs/drafts/a.md")
        line = self.context(tool_use_id="toolu_40_0")
        warning = turn_budget.warning(40, 80)["hookSpecificOutput"]["additionalContext"]
        self.assertTrue(line.startswith(warning + "\n"), line)
        self.assertIn("docs/drafts/a.md", line)
        self.assertIsNone(self.answer(tool_use_id="toolu_40_0"))

    def test_a_check_that_raises_leaves_the_warning(self):
        self.put(self.worktree, "docs/drafts/a.md")
        with mock.patch.object(gate_on_stop, "unsaved_output", side_effect=RuntimeError("bug")):
            self.assertEqual(self.answer(tool_use_id="toolu_40_0"), turn_budget.warning(40, 80))

    def test_a_notice_before_the_warning_turn_leaves_the_warning_due(self):
        self.put(self.worktree, "docs/drafts/a.md")
        self.assertNotIn("Turn budget", self.context(tool_use_id="toolu_39_0"))
        self.assertEqual(self.answer(tool_use_id="toolu_40_0"), turn_budget.warning(40, 80))

    def test_a_git_that_times_out_leaves_the_warning_given_and_claimed_once(self):
        self.put(self.worktree, "docs/drafts/a.md")
        seen = []
        unbounded = self.git_that_hangs(seen)
        self.assertEqual(self.answer(tool_use_id="toolu_40_0"), turn_budget.warning(40, 80))
        self.assertEqual(unbounded, [], "the notice ran git without a timeout")
        self.assertEqual(self.markers(), [f"{AGENT_ID}-40"])
        self.assertIsNone(self.answer(tool_use_id="toolu_40_0"))
        self.assertEqual(self.markers(), [f"{AGENT_ID}-40"])

    def test_a_warning_that_raises_leaves_the_notice_and_the_hook_exits_0(self):
        # #1345 AC3: the notice is claimed before the warning is read, so a warning that
        # raises must not lose it.
        self.put(self.worktree, "docs/drafts/a.md")
        with mock.patch.object(turn_budget, "turn_warning", side_effect=RuntimeError("bug")):
            line = self.context(tool_use_id="toolu_40_0")
        self.assertIn("docs/drafts/a.md", line)
        self.assertNotIn("Turn budget", line)
        self.put(self.worktree, "docs/drafts/b.md")
        stdout = io.StringIO()
        with mock.patch.object(turn_budget, "turn_warning", side_effect=RuntimeError("bug")), \
                mock.patch.object(sys, "stdin", io.StringIO(json.dumps(
                    self.payload(tool_use_id="toolu_40_0")))), \
                mock.patch.object(sys, "stdout", stdout):
            self.assertEqual(turn_budget.main(), 0)
        self.assertIn("docs/drafts/b.md", stdout.getvalue())

    def test_the_notice_is_read_before_the_warning_is_claimed(self):
        # A hook killed while git runs has then claimed no warning: the next call gives it.
        self.put(self.worktree, "docs/drafts/a.md")
        seen = []
        self.git_that_hangs(seen)
        self.assertEqual(self.answer(tool_use_id="toolu_40_0"), turn_budget.warning(40, 80))
        self.assertEqual(seen, [[]], "the warning marker was claimed before git ran")


class StopCheckTest(WorktreeCase):
    """AC3: the SubagentStop check still blocks once and names each file."""

    def stop(self, **extra):
        payload = {"hook_event_name": "SubagentStop", "cwd": str(self.worktree), **extra}
        return gate_on_stop.run_gate(payload, self.worktree, {})

    def test_the_stop_still_blocks_once_and_names_each_file_after_the_notice(self):
        self.put(self.worktree, "docs/research/report.md")
        self.put(self.worktree, "docs/tasks/plan.md")
        self.assertIn("docs/research/report.md", self.context())
        code, message = self.stop()
        self.assertEqual(code, 2)
        self.assertTrue(message.startswith("Ignored output: 2 gitignored file(s)"), message)
        self.assertIn("docs/research/report.md", message)
        self.assertIn("docs/tasks/plan.md", message)
        self.assertIn("hand-back report", message)
        self.assertIn("then stop", message)
        self.assertEqual(gate_on_stop.blocked_by(code, message), ["ignored-output"])
        self.assertEqual(self.stop(stop_hook_active=True), (0, ""))

    def test_the_stop_and_the_notice_read_the_same_files(self):
        self.put(self.root, "docs/tasks/same.md", "same\n")
        self.put(self.worktree, "docs/tasks/same.md", "same\n")
        self.put(self.worktree, "docs/tasks/plan.md")
        self.put(self.worktree, "docs/other/notes.md")
        self.assertEqual(gate_on_stop.unsaved_output(self.worktree), ["docs/tasks/plan.md"])
        notice = self.context()
        message = self.stop()[1]
        for text in (notice, message):
            self.assertIn("docs/tasks/plan.md", text)
            self.assertNotIn("same.md", text)
            self.assertNotIn("notes.md", text)

    def test_the_stop_check_gives_git_no_timeout(self):
        # The timeout belongs to the notice: the stop check waits for git as it did.
        self.put(self.worktree, "docs/tasks/plan.md")
        limits = []

        def run(real, command, *args, **kwargs):
            if command[:2] in (["git", "ls-files"], ["git", "rev-parse"]):
                limits.append(kwargs.get("timeout"))
            return real(command, *args, **kwargs)

        self.git_stand_in(run)
        self.assertEqual(self.stop()[0], 2)
        self.assertGreaterEqual(len(limits), 2)
        self.assertEqual(set(limits), {None})

    def test_a_clean_worktree_passes_the_stop(self):
        self.assertEqual(self.stop(), (0, ""))


if __name__ == "__main__":
    unittest.main()
