"""The integrity check at a subagent's stop (template ADR 0070, decision 3; #1719).

On Claude Code's SubagentStop, `gate_on_stop.py` runs checks (a) and (b) of the integrity core
(`integrity.py`) before its first git command, then (c) and (d) when they apply, and all of them
again after the lint and test gates. It blocks the stop once with the findings; under
`stop_hook_active` it does not block again.

Each test builds a main checkout with a bare `origin`, a sprint branch pushed there (E), and a
linked worktree the subagent stops in. The hook runs in process (`gate_on_stop.main`), so a test
can see the processes it starts and stand in for the network.

Run: python3 -m unittest discover -s .agents/policy/tests -p 'test_gate_on_stop_integrity.py'
"""
import contextlib
import io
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

import gate_on_stop  # noqa: E402
import integrity  # noqa: E402

SPRINT = "feat/sprint-3-demo"
GIT_ENV = {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
           "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com"}
MAIN_CONFIG = {"delivery_mode": "delegated", "protected_paths": [".agents/policy/"],
               "agent_records": False}


class StopIntegrityTest(unittest.TestCase):
    """A main checkout on its sprint branch at E, and a clean linked worktree."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(os.path.realpath(self._tmp.name))
        self.origin = self.tmp / "origin.git"
        self.main = self.tmp / "main"
        self.worktree = self.tmp / "wt"
        self.git("init", "-q", "--bare", "-b", "main", str(self.origin), cwd=self.tmp)
        self.main.mkdir()
        self.git("init", "-q", "-b", "main")
        self.write(".agents/config.json", json.dumps(MAIN_CONFIG))
        self.write(".agents/policy/guard.py", "GUARD = 1\n")
        self.write("scripts/helper.py", "HELPER = 1\n")
        for name in (".agents/config.json", ".agents/policy/guard.py", "scripts/helper.py"):
            self.git("add", name)
        self.git("commit", "-q", "-m", "init")
        self.git("branch", "dev")
        self.git("remote", "add", "origin", str(self.origin))
        self.git("switch", "-q", "-c", SPRINT)
        self.git("push", "-q", "origin", SPRINT)
        self.git("worktree", "add", "-q", "--detach", str(self.worktree))
        self.common = self.main / ".git"

    def git(self, *args, cwd=None):
        return subprocess.run(["git", "-c", "maintenance.auto=false", *args],
                              cwd=cwd or self.main, env={**os.environ, **GIT_ENV},
                              capture_output=True, text=True, check=True).stdout.strip()

    def write(self, name, text, root=None):
        path = (root or self.main) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def payload(self, **extra):
        return {"hook_event_name": "SubagentStop", "agent_id": "a1",
                "agent_type": "implementer", "cwd": str(self.worktree), **extra}

    def hook(self, **extra):
        """(exit code, stderr) of the hook on the subagent's stop, run in process."""
        err = io.StringIO()
        stdin = io.StringIO(json.dumps(self.payload(**extra)))
        with mock.patch.dict(os.environ, GIT_ENV), mock.patch.object(sys, "stdin", stdin), \
                contextlib.redirect_stderr(err):
            os.environ.pop("CLAUDE_PROJECT_DIR", None)
            code = gate_on_stop.main()
        return code, err.getvalue()

    def plant_hook(self):
        return self.write("hooks/post-checkout", "#!/bin/sh\n", root=self.common)

    def plant_program_key(self):
        with open(self.common / "config", "a", encoding="utf-8") as config:
            config.write("[core]\n\tfsmonitor = /bin/true\n")

    def push_config(self, config):
        """Commit `config` as the main checkout's `.agents/config.json` and push it: E's copy."""
        self.write(".agents/config.json", json.dumps(config))
        self.git("commit", "-q", "-am", "config")
        self.git("push", "-q", "origin", SPRINT)


class GitDirectoryAtStopTest(StopIntegrityTest):
    """AC1: a planted hook or program key blocks the stop once, before any git command, and
    after the gates when they planted it."""

    def test_a_planted_hook_blocks_before_any_git_command(self):
        hook = self.plant_hook()
        with mock.patch("subprocess.run", wraps=subprocess.run) as run:
            code, err = self.hook()
        self.assertEqual(code, 2, err)
        self.assertIn("Integrity check:", err)
        self.assertIn(str(hook), err)
        commands = [call.args[0] if call.args else call.kwargs.get("args")
                    for call in run.call_args_list]
        self.assertEqual([c for c in commands if "git" in str(c)], [])

    def test_a_planted_program_key_blocks_and_is_named(self):
        self.plant_program_key()
        code, err = self.hook()
        self.assertEqual(code, 2, err)
        self.assertIn("Integrity check:", err)
        self.assertIn("core.fsmonitor", err)
        self.assertIn(str(self.common / "config"), err)

    def test_a_hook_the_gates_plant_is_found_after_them(self):
        hook = self.common / "hooks" / "pre-push"
        plant = (f"{sys.executable} -c \"import pathlib; "
                 f"pathlib.Path(r'{hook}').write_text('#!/bin/sh')\"")
        self.write(".agents/config.json", json.dumps({"test_command": plant,
                                                      "agent_records": False}),
                   root=self.worktree)
        code, err = self.hook()
        self.assertTrue(hook.exists(), "the gate did not run")
        self.assertEqual(code, 2, err)
        self.assertIn("Integrity check:", err)
        self.assertIn(f"{hook}: a hook git runs (not a *.sample file) (after the gates)", err)

    def test_the_stop_is_blocked_once(self):
        self.plant_hook()
        self.plant_program_key()
        self.assertEqual(self.hook(stop_hook_active=True), (0, ""))

    def test_a_blocked_stop_is_recorded_as_blocked_by_the_integrity_check(self):
        self.plant_program_key()
        code, err = self.hook()
        self.assertEqual(gate_on_stop.blocked_by(code, err), ["integrity"])

    def test_a_stop_blocked_before_git_writes_its_stop_record(self):
        # The block before any git command still records the stop, without git (#1746).
        records = self.tmp / "records.jsonl"
        self.write(".agents/config.json", json.dumps({"agent_records": True}),
                   root=self.worktree)
        self.plant_program_key()
        with mock.patch.dict(os.environ, {"AGENT_RECORDS_FILE": str(records)}), \
                mock.patch("subprocess.run", wraps=subprocess.run) as run:
            code, err = self.hook()
        self.assertEqual(code, 2, err)
        commands = [call.args[0] if call.args else call.kwargs.get("args")
                    for call in run.call_args_list]
        self.assertEqual([c for c in commands if "git" in str(c)], [])
        rows = [json.loads(line) for line in records.read_text().splitlines()]
        self.assertEqual(len(rows), 1, rows)
        self.assertEqual(rows[0]["event"], "stop")
        self.assertEqual(rows[0]["outcome"], "blocked")
        self.assertEqual(rows[0]["blocked_by"], ["integrity"])
        self.assertEqual(rows[0]["agent_id"], "a1")
        self.assertEqual(rows[0]["worktree"], str(self.worktree))


class MainCheckoutAtStopTest(StopIntegrityTest):
    """AC2: in `delegated` mode, check (c) compares the main checkout with E; a main checkout off
    its sprint branch blocks once naming the switch back; check (d) reads the role starts since
    the sprint's start."""

    def head(self):
        return self.git("rev-parse", "HEAD")

    def test_a_clean_main_checkout_at_e_passes(self):
        self.assertEqual(self.hook(), (0, ""))

    def test_a_changed_protected_file_blocks_naming_it(self):
        self.write(".agents/policy/guard.py", "GUARD = 2\n")
        code, err = self.hook()
        self.assertEqual(code, 2, err)
        self.assertIn("Integrity check:", err)
        self.assertIn(".agents/policy/guard.py", err)

    def test_an_untracked_script_blocks_naming_it(self):
        self.write("scripts/json.py", "PLANTED = 1\n")
        code, err = self.hook()
        self.assertEqual(code, 2, err)
        self.assertIn("scripts/json.py", err)

    def test_a_head_other_than_e_names_both_shas(self):
        expected = self.head()
        self.write("notes.txt", "local\n")
        self.git("add", "notes.txt")
        self.git("commit", "-q", "-m", "local")
        code, err = self.hook()
        self.assertEqual(code, 2, err)
        self.assertIn(self.head(), err)
        self.assertIn(expected, err)

    def test_a_detached_main_checkout_names_the_switch_back(self):
        self.git("switch", "-q", "--detach")
        code, err = self.hook()
        self.assertEqual(code, 2, err)
        self.assertIn("Integrity check:", err)
        self.assertIn(f"`git -C {self.main} switch {SPRINT}`", err)
        self.assertIn(f"detached at {self.head()[:12]}", err)

    def test_a_main_checkout_on_a_ticket_branch_names_the_switch_back(self):
        self.git("switch", "-q", "-c", "feat/ticket-3.1-demo")
        code, err = self.hook()
        self.assertEqual(code, 2, err)
        self.assertIn("on the ticket branch feat/ticket-3.1-demo", err)
        self.assertIn(f"`git -C {self.main} switch {SPRINT}`", err)

    def test_a_local_sprint_branch_origin_lacks_blocks_naming_it(self):
        # origin answers without the branch: not offline, so (c) is no note but a finding.
        local = "feat/sprint-9-local"
        self.git("switch", "-q", "-c", local)
        self.write(".agents/policy/guard.py", "GUARD = 2\n")
        code, err = self.hook()
        self.assertEqual(code, 2, err)
        self.assertIn("Integrity check:", err)
        self.assertIn(f"refs/heads/{local}", err)
        self.assertIn("origin", err)
        self.assertNotIn("(c) not run", err)

    def test_a_git_directory_finding_inside_expected_commit_blocks(self):
        planted = integrity.IntegrityError(f"{self.common}/hooks/pre-push: a hook git runs")
        with mock.patch.object(integrity, "expected_commit", side_effect=planted):
            code, err = self.hook()
        self.assertEqual(code, 2, err)
        self.assertIn("Integrity check:", err)
        self.assertIn("hooks/pre-push", err)
        self.assertNotIn("(c) not run", err)

    def test_a_supervised_mode_written_only_in_the_main_checkout_does_not_skip_c(self):
        # The mode is E's copy: a write to the main checkout's config cannot switch (c) off.
        self.write(".agents/config.json", json.dumps({"delivery_mode": "supervised"}))
        self.write(".agents/policy/guard.py", "GUARD = 2\n")
        code, err = self.hook()
        self.assertEqual(code, 2, err)
        self.assertIn(".agents/policy/guard.py", err)
        self.assertNotIn("skipped", err)

    def test_a_detached_main_checkout_with_a_written_supervised_mode_still_blocks(self):
        self.write(".agents/config.json", json.dumps({"delivery_mode": "supervised"}))
        self.git("switch", "-q", "--detach")
        code, err = self.hook()
        self.assertEqual(code, 2, err)
        self.assertIn(f"`git -C {self.main} switch {SPRINT}`", err)

    def test_prototype_mode_runs_the_check_too(self):
        self.write(".agents/config.json", json.dumps({**MAIN_CONFIG,
                                                      "delivery_mode": "prototype"}))
        self.git("commit", "-q", "-am", "prototype")
        self.git("push", "-q", "origin", SPRINT)
        self.write(".agents/policy/guard.py", "GUARD = 2\n")
        code, err = self.hook()
        self.assertEqual(code, 2, err)
        self.assertIn(".agents/policy/guard.py", err)

    def records(self, launch, start, stop=None):
        """A launch record row and the session records of one subagent run."""
        self.write("agents/launches.jsonl", json.dumps(
            {"time": launch, "id": "l1", "role": "implementer"}) + "\n", root=self.common)
        rows = [{"record": "session", "event": "start", "runtime": "claude",
                 "agent_id": "old1", "agent_type": "implementer", "time": start}]
        if stop:
            rows.append({"record": "session", "event": "stop", "outcome": "stopped",
                         "runtime": "claude", "agent_id": "old1", "time": stop})
        self.write(integrity.SESSION_RECORDS, "".join(json.dumps(r) + "\n" for r in rows))

    def test_a_launch_while_a_subagent_runs_blocks(self):
        self.records("2999-01-01T00:02:00+00:00", "2999-01-01T00:01:00+00:00")
        code, err = self.hook()
        self.assertEqual(code, 2, err)
        self.assertIn("launch l1 (implementer)", err)
        self.assertIn("old1", err)

    def test_a_subagent_without_an_end_before_the_sprint_start_is_no_finding(self):
        # A subagent capped by its turn limit leaves no stop record (live check Q7): from an
        # earlier sprint, before the sprint branch was created, it no longer counts.
        self.records("2999-01-01T00:02:00+00:00", "2000-01-01T00:00:00+00:00")
        self.assertEqual(self.hook(), (0, ""))

    def test_without_a_reflog_role_starts_are_reported_as_not_run(self):
        (self.common / "logs" / "refs" / "heads" / "feat" / "sprint-3-demo").unlink()
        self.records("2999-01-01T00:02:00+00:00", "2999-01-01T00:01:00+00:00")
        code, err = self.hook()
        self.assertEqual(code, 0, err)
        self.assertIn("Integrity note:", err)
        self.assertIn("(d) not run", err)


class SkippedOutsideSprintDeliveryTest(StopIntegrityTest):
    """AC3: in `supervised` mode, or with the main checkout on `dev`, (c) and (d) are skipped
    with one line, and (a) and (b) still run."""

    def supervised(self):
        self.push_config({"delivery_mode": "supervised"})

    def assert_one_skip_line(self, code, err):
        self.assertEqual(code, 0, err)
        lines = err.strip().splitlines()
        self.assertEqual(len(lines), 1, err)
        self.assertTrue(lines[0].startswith("Integrity note:"), err)
        self.assertIn("(c) and (d) skipped", lines[0])

    def test_supervised_mode_skips_c_and_d_with_one_line(self):
        self.supervised()
        self.write(".agents/policy/guard.py", "GUARD = 2\n")
        self.assert_one_skip_line(*self.hook())

    def test_supervised_mode_still_runs_a_and_b(self):
        self.supervised()
        self.plant_hook()
        code, err = self.hook()
        self.assertEqual(code, 2, err)
        self.assertIn("Integrity check:", err)

    def test_a_config_without_a_mode_is_supervised(self):
        self.push_config({})
        self.assert_one_skip_line(*self.hook())

    def test_the_skip_line_names_e_as_the_mode_source(self):
        self.supervised()
        code, err = self.hook()
        self.assert_one_skip_line(code, err)
        self.assertIn(f"at E {self.git('rev-parse', 'HEAD')[:12]}", err)

    def test_offline_the_main_checkouts_mode_is_used_and_named(self):
        self.write(".agents/config.json", json.dumps({"delivery_mode": "supervised"}))
        self.git("remote", "set-url", "origin", str(self.tmp / "missing.git"))
        code, err = self.hook()
        self.assert_one_skip_line(code, err)
        self.assertIn(f"in {self.main / '.agents' / 'config.json'}", err)
        self.assertIn("E is unknown", err)

    def test_a_main_checkout_on_dev_skips_c_and_d_with_one_line(self):
        self.git("switch", "-q", "dev")
        self.write(".agents/policy/guard.py", "GUARD = 2\n")
        code, err = self.hook()
        self.assert_one_skip_line(code, err)
        self.assertIn("dev", err)

    def test_a_main_checkout_on_dev_still_runs_a_and_b(self):
        self.git("switch", "-q", "dev")
        self.plant_program_key()
        code, err = self.hook()
        self.assertEqual(code, 2, err)
        self.assertIn("core.fsmonitor", err)


class OfflineTest(StopIntegrityTest):
    """AC4: when `git ls-remote` fails or times out after 10 s, (c) is reported as not run and
    does not block the stop."""

    def test_a_failing_ls_remote_reports_c_as_not_run(self):
        self.git("remote", "set-url", "origin", str(self.tmp / "missing.git"))
        self.write(".agents/policy/guard.py", "GUARD = 2\n")
        code, err = self.hook()
        self.assertEqual(code, 0, err)
        self.assertNotIn("Integrity check:", err)
        self.assertIn("Integrity note:", err)
        self.assertIn("(c) not run", err)
        self.assertIn(f"delivery_mode read from {self.main / '.agents' / 'config.json'}", err)

    def test_a_timed_out_ls_remote_after_10_s_reports_c_as_not_run(self):
        self.write(".agents/policy/guard.py", "GUARD = 2\n")
        timed_out = integrity.RemoteUnavailable(
            "git ls-remote origin refs/heads/x did not run: timed out after 10 seconds")
        with mock.patch.object(integrity, "expected_commit", side_effect=timed_out) as expected, \
                mock.patch.object(integrity, "check_protected") as protected:
            code, err = self.hook()
        self.assertEqual(code, 0, err)
        self.assertIn("(c) not run", err)
        self.assertIn("timed out after 10 seconds", err)
        self.assertEqual(expected.call_args.kwargs.get("timeout"), 10)
        protected.assert_not_called()

    def test_offline_a_and_b_still_block(self):
        self.git("remote", "set-url", "origin", str(self.tmp / "missing.git"))
        self.plant_hook()
        code, err = self.hook()
        self.assertEqual(code, 2, err)


class OtherOutcomesTest(StopIntegrityTest):
    """AC5: with a clean state, the stop gate, the process guard, the ignored-output check and
    the deny-redo check keep their answer; the only addition is the skip line where (c) and
    (d) do not apply."""

    def gate_config(self):
        config = {"test_command": "exit 3", "agent_records": False}
        self.write(".agents/config.json", json.dumps(config), root=self.worktree)
        return config

    def expected(self, config):
        return gate_on_stop.run_gate(self.payload(), self.worktree, config)

    def assert_unchanged(self, got, want):
        """The hook prints run_gate's message as it is, and nothing else."""
        self.assertEqual(got, (want[0], want[1] + "\n" if want[1] else ""))

    def test_the_stop_gate_keeps_its_answer_in_sprint_delivery(self):
        want = self.expected(self.gate_config())
        code, err = self.hook()
        self.assert_unchanged((code, err), want)
        self.assertEqual(gate_on_stop.blocked_by(code, err), ["gate"])

    def test_the_stop_gate_keeps_its_answer_with_the_skip_line(self):
        self.push_config({"delivery_mode": "supervised"})
        want_code, want = self.expected(self.gate_config())
        code, err = self.hook()
        self.assertEqual(code, want_code)
        self.assertTrue(err.startswith(want), err)
        rest = err[len(want):].strip().splitlines()
        self.assertEqual(len(rest), 1, err)
        self.assertTrue(rest[0].startswith("Integrity note:"), err)
        self.assertEqual(gate_on_stop.blocked_by(code, err), ["gate"])

    def test_the_process_guard_keeps_its_answer(self):
        with mock.patch.object(gate_on_stop.session_guard, "lingering_processes",
                               return_value=[(7, "sleep 60")]):
            want = gate_on_stop.run_gate(self.payload(), self.worktree, MAIN_CONFIG)
            code, err = self.hook()
        self.assert_unchanged((code, err), want)
        self.assertEqual(gate_on_stop.blocked_by(code, err), ["guard"])

    def test_the_ignored_output_check_keeps_its_answer(self):
        self.write("docs/tasks/plan.md", "plan\n", root=self.worktree)
        self.write(".gitignore", "docs/tasks/\n", root=self.worktree)
        want = gate_on_stop.run_gate(self.payload(), self.worktree, MAIN_CONFIG)
        code, err = self.hook()
        self.assertEqual(want[0], 2, want)
        self.assert_unchanged((code, err), want)

    def test_the_deny_redo_check_keeps_its_answer(self):
        found = [{"route": "file", "command": "rm x.py", "reason": "no", "tool": "Write",
                  "path": "x.py"}]
        with mock.patch.object(gate_on_stop, "deny_redos", return_value=found):
            want = gate_on_stop.run_gate(self.payload(), self.worktree, MAIN_CONFIG, found)
            code, err = self.hook()
        self.assert_unchanged((code, err), want)
        self.assertEqual(gate_on_stop.blocked_by(code, err), ["deny-redo"])

    def test_the_main_sessions_stop_runs_no_integrity_check(self):
        self.plant_hook()
        code, err = self.hook(hook_event_name="Stop", cwd=str(self.worktree))
        self.assertNotIn("Integrity", err)

    def test_a_grok_subagent_stop_runs_no_integrity_check(self):
        self.plant_hook()
        code, err = self.hook(hookEventName="subagent_stop")
        self.assertNotIn("Integrity", err)


if __name__ == "__main__":
    unittest.main()
