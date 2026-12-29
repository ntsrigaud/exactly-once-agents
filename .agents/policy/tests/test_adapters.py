"""Contract tests for the runtime adapters and their hook wiring.

Each adapter is executed as a script (in process through script_harness, and as a real
subprocess in one test per adapter) with the payload format its runtime documents:
- Claude Code: https://code.claude.com/docs/en/hooks
- Antigravity: https://antigravity.google/docs/hooks/

Run: python3 -m unittest discover -s .agents/policy/tests -v
"""
import errno
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

POLICY_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = POLICY_DIR.parents[1]
sys.path.insert(0, str(POLICY_DIR))

import gate_on_stop  # noqa: E402
import policy  # noqa: E402
import policy_isolation  # noqa: E402
import session_guard  # noqa: E402
import session_records  # noqa: E402
from script_harness import run_script as run_in_process  # noqa: E402

# The process guard reads /proc and is skipped where it is missing (macOS, template ADR 0040).
HAS_PROC = (session_guard.PROC / "self" / "cwd").exists()


def setUpModule():
    # The adapters run in process judge the template's rules, never a project's file (#1314).
    policy_isolation.isolate_project_policy()
    # The adapters append each deny or ask and each subagent start and stop to the main
    # checkout's records (#584); these tests write them to a scratch file instead.
    records = tempfile.TemporaryDirectory()
    patcher = mock.patch.dict(os.environ, {session_records.ENV_FILE:
                                           str(Path(records.name) / "records.jsonl")})
    patcher.start()
    unittest.addModuleCleanup(records.cleanup)
    unittest.addModuleCleanup(patcher.stop)
    # The hooks judge a plain session unless a test binds a role itself (the Antigravity case):
    # a role the launcher started would otherwise anchor every hook command and bind every
    # adapter run here to that role (#1094). The patcher above restores them.
    for name in ("AGENT_ROLE", "AGENT_LAUNCH_ID", "AGENTS_HOOK_ROOT"):
        os.environ.pop(name, None)


def run_script(name, stdin, cwd=REPO_ROOT, env=None, in_process=True):
    """Run an adapter on `stdin`; in process (script_harness) unless `in_process` is False, then
    from a copy of the policy directory without the project's file (#1350)."""
    if in_process:
        return run_in_process(POLICY_DIR / name, input=stdin, cwd=cwd, env=env)
    return subprocess.run(
        [sys.executable, str(policy_isolation.policy_copy() / name)],
        input=stdin, capture_output=True, text=True, cwd=cwd, env=env, timeout=30,
    )


def without_hook_root():
    """The environment of a hook command run from the policy copy: without AGENTS_HOOK_ROOT,
    which would start that checkout's adapter instead of the copy's (#1350 AC1)."""
    return {k: v for k, v in os.environ.items() if k != "AGENTS_HOOK_ROOT"}


def claude_payload(command, tool="Bash", agent_type=None, cwd=REPO_ROOT):
    payload = {
        "hook_event_name": "PreToolUse",
        "tool_name": tool,
        "tool_input": {"command": command, "description": "test"},
        "cwd": str(cwd),
    }
    if agent_type:
        # Claude Code adds agent_type and agent_id when a subagent makes the call.
        payload["agent_type"] = agent_type
        payload["agent_id"] = f"{agent_type}-1"
    return json.dumps(payload)


def agy_payload(command, tool="run_command"):
    return json.dumps({
        "toolCall": {"name": tool, "args": {"CommandLine": command}},
        "stepIdx": 0,
        "workspacePaths": [str(REPO_ROOT)],
    })


class ClaudeAdapterTest(unittest.TestCase):
    def test_deny_exits_2_with_reason_on_stderr(self):
        # The hook contract end to end: a real interpreter, its exit status and stderr.
        result = run_script("adapter_claude.py", claude_payload("docker compose down"),
                            in_process=False)
        self.assertEqual(result.returncode, 2)
        self.assertIn("docker compose", result.stderr)

    def test_ask_emits_permission_decision(self):
        result = run_script("adapter_claude.py", claude_payload("gh pr merge 3"))
        self.assertEqual(result.returncode, 0)
        out = json.loads(result.stdout)["hookSpecificOutput"]
        self.assertEqual(out["hookEventName"], "PreToolUse")
        self.assertEqual(out["permissionDecision"], "ask")
        self.assertTrue(out["permissionDecisionReason"])

    def test_allow_defers_to_native_permissions(self):
        result = run_script("adapter_claude.py", claude_payload("git status"))
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stdout.strip(), "")

    def test_staging_a_directory_is_denied_from_the_payload_cwd(self):
        # `.agents` is tracked, so it exists in every checkout of the template and of a project.
        result = run_script("adapter_claude.py", claude_payload("git add .agents"))
        self.assertEqual(result.returncode, 2)
        self.assertIn("Directory-level staging", result.stderr)
        self.assertEqual(run_script("adapter_claude.py", claude_payload("git add README.md")).returncode, 0)

    def test_other_tools_are_ignored(self):
        result = run_script("adapter_claude.py", claude_payload("docker compose down", tool="Read"))
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stdout.strip(), "")

    def test_malformed_payload_fails_closed(self):
        for stdin in ["{bad", "", json.dumps({"tool_name": "Bash"})]:
            with self.subTest(stdin=stdin):
                self.assertEqual(run_script("adapter_claude.py", stdin).returncode, 2)

    def test_global_options_do_not_hide_a_gate(self):
        result = run_script("adapter_claude.py", claude_payload("git -C . push origin dev"))
        self.assertEqual(json.loads(result.stdout)["hookSpecificOutput"]["permissionDecision"], "ask")
        result = run_script("adapter_claude.py", claude_payload("git -C .. add ."))
        self.assertEqual(result.returncode, 2)

    def test_the_reviewer_subagent_is_read_only_for_gh_and_git(self):
        for command in ["git push origin feat/x", "gh pr review 3 --approve", "git commit -m x"]:
            with self.subTest(command=command):
                result = run_script("adapter_claude.py", claude_payload(command, agent_type="reviewer"))
                self.assertEqual(result.returncode, 2)
                self.assertIn("read-only", result.stderr)
        # A body file the hook can read (#150 denies one it cannot).
        for command in ["gh pr view 3", "git diff a..b",
                        f"gh pr comment 3 --body-file {Path(__file__).resolve()}"]:
            with self.subTest(command=command):
                result = run_script("adapter_claude.py", claude_payload(command, agent_type="reviewer"))
                self.assertEqual((result.returncode, result.stdout.strip()), (0, ""))

    def make_checkouts(self):
        """A main checkout (its `.git` is a directory) holding a linked worktree (its `.git` is
        a `gitdir:` file), as `claude --worktree` lays them out; the decision on a subagent's
        commit depends on which one the hook's cwd names (#1134)."""
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        main = tmp / "repo"
        admin = main / ".git" / "worktrees" / "agent-x"
        admin.mkdir(parents=True)
        (admin / "commondir").write_text("../..\n")
        worktree = main / ".claude" / "worktrees" / "agent-x"
        worktree.mkdir(parents=True)
        (worktree / ".git").write_text(f"gitdir: {admin}\n")
        (admin / "gitdir").write_text(f"{worktree}/.git\n")
        return main, worktree

    def test_the_adapter_passes_the_subagent_type_to_the_policy(self):
        # The implementer's commit in its own worktree is allowed, while the reviewer's is
        # denied as read-only: the decision follows the payload's agent_type.
        main, worktree = self.make_checkouts()
        result = run_script("adapter_claude.py", claude_payload(
            "git commit -m x", agent_type="implementer", cwd=worktree))
        self.assertEqual((result.returncode, result.stdout.strip()), (0, ""))
        result = run_script("adapter_claude.py", claude_payload(
            "git commit -m x", agent_type="reviewer", cwd=worktree))
        self.assertEqual(result.returncode, 2)
        self.assertIn("read-only", result.stderr)

    def test_an_implementer_commit_in_the_main_checkout_is_denied(self):
        main, worktree = self.make_checkouts()
        result = run_script("adapter_claude.py", claude_payload(
            "git commit -m x", agent_type="implementer", cwd=main))
        self.assertEqual(result.returncode, 2)
        self.assertIn("main checkout", result.stderr)


def grok_payload(command, tool="Bash", event="pre_tool_use", cwd=REPO_ROOT, **extra):
    """A Grok Build PreToolUse envelope sent to a Claude-format hook (#1122): Grok's camelCase
    keys beside the snake_case aliases, here with a `tool_name` the Claude adapter would judge."""
    payload = {
        "hookEventName": event, "hook_event_name": "PreToolUse", "sessionId": "grok-session-1",
        "cwd": str(cwd), "workspaceRoot": str(cwd), "toolName": "run_terminal_command",
        "tool_name": tool, "toolInput": {"command": command}, "tool_input": {"command": command},
    }
    payload.update(extra)
    return json.dumps(payload)


class ClaudeAdapterUnderGrokTest(unittest.TestCase):
    """Grok Build runs the .claude/settings.json hooks beside its own, and adapter_grok.py
    judges its calls: the Claude adapter steps aside on the Grok envelope (#1122)."""

    def setUp(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        self.file = tmp / "records.jsonl"
        patcher = mock.patch.dict(os.environ, {session_records.ENV_FILE: str(self.file)})
        patcher.start()
        self.addCleanup(patcher.stop)

    def assert_steps_aside(self, stdin, in_process=True):
        result = run_script("adapter_claude.py", stdin, in_process=in_process)
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))
        self.assertFalse(self.file.exists(), "the Grok call was recorded")

    def test_a_grok_bash_call_is_left_to_the_grok_adapter(self):
        # Denied, asked, and allowed under Claude Code: no answer and no record under Grok.
        for command in ("docker compose down", "git add -A", "gh pr merge 3", "git status"):
            for event in ("pre_tool_use", "PreToolUse"):
                with self.subTest(command=command, event=event):
                    self.assert_steps_aside(grok_payload(command, event=event))

    def test_a_grok_subagent_call_is_left_to_the_grok_adapter(self):
        self.assert_steps_aside(grok_payload("git push origin feat/x", subagentType="reviewer",
                                             agent_type="reviewer", agent_id="r-1"))

    def test_a_grok_file_tool_call_is_left_to_the_grok_adapter(self):
        payload = json.loads(grok_payload("", tool="Write"))
        payload["tool_input"] = {"file_path": ".claude/settings.json", "content": "{}"}
        self.assert_steps_aside(json.dumps(payload))

    def test_a_grok_call_steps_aside_in_a_real_interpreter(self):
        self.assert_steps_aside(grok_payload("docker compose down"), in_process=False)

    def test_a_grok_verdict_post_is_not_recorded_here(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        subprocess.run(["git", "init", "-q", str(tmp)], check=True)
        (tmp / "verdict.md").write_text(VerdictRecordTest.VERDICT)
        self.assert_steps_aside(grok_payload(VerdictRecordTest.POST, cwd=tmp,
                                             subagentType="reviewer", agent_type="reviewer",
                                             agent_id="r-1"))
        self.assertFalse((tmp / ".git" / "agents" / "verdicts.jsonl").exists())

    def test_a_claude_code_call_is_still_judged(self):
        # The same call without Grok's `hookEventName` is Claude Code's, judged as before.
        payload = json.loads(grok_payload("docker compose down"))
        del payload["hookEventName"]
        result = run_script("adapter_claude.py", json.dumps(payload))
        self.assertEqual(result.returncode, 2)
        self.assertIn("Blocked by repository policy", result.stderr)
        self.assertTrue(self.file.exists())


class ReviewScriptCheckTest(unittest.TestCase):
    """`is_script` (#298, template ADR 0021): a `review_commands` entry naming
    `python3 scripts/<name>.py` runs only a regular file of the checkout, reached through no
    symlink."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name, "checkout")
        (self.root / ".git").mkdir(parents=True)
        scripts = self.root / "scripts"
        scripts.mkdir()
        (scripts / "ok.py").write_text("print('ok')\n", encoding="utf-8")
        (scripts / "dir.py").mkdir()
        outside = Path(tmp.name, "outside")
        outside.mkdir()
        (outside / "evil.py").write_text("print('evil')\n", encoding="utf-8")
        (scripts / "link.py").symlink_to("ok.py")
        (scripts / "out.py").symlink_to(outside / "evil.py")
        # A checkout whose `scripts` directory is itself a symlink.
        self.linked = Path(tmp.name, "linked")
        (self.linked / ".git").mkdir(parents=True)
        (self.linked / "scripts").symlink_to(scripts)
        # A directory that is not a checkout.
        self.bare = Path(tmp.name, "bare")
        (self.bare / "scripts").mkdir(parents=True)
        (self.bare / "scripts" / "ok.py").write_text("print('ok')\n", encoding="utf-8")

    def test_only_a_regular_file_reached_through_no_symlink_is_a_script(self):
        import adapter_claude
        is_script = adapter_claude.script_predicate(str(self.root))
        self.assertTrue(is_script("scripts/ok.py"))
        for path in ("scripts/link.py", "scripts/out.py", "scripts/missing.py",
                     "scripts/dir.py", "scripts/../scripts/ok.py",
                     str(self.root / "scripts" / "ok.py"), "", "scripts"):
            with self.subTest(path=path):
                self.assertFalse(is_script(path))
        self.assertFalse(adapter_claude.script_predicate(str(self.linked))("scripts/ok.py"))
        self.assertFalse(adapter_claude.script_predicate(str(self.bare))("scripts/ok.py"))
        self.assertIsNone(adapter_claude.script_predicate(None))
        self.assertIsNone(adapter_claude.script_predicate(""))

    def test_the_hook_passes_the_check_for_the_payload_cwd(self):
        config = {"review_commands": ["python3 scripts/ok.py", "python3 scripts/link.py",
                                      "python3 scripts/out.py", "python3 scripts/missing.py"]}
        with mock.patch.object(policy, "load_config", return_value=config):
            result = run_script("adapter_claude.py", claude_payload(
                "python3 scripts/ok.py", agent_type="reviewer", cwd=self.root))
            self.assertEqual((result.returncode, result.stdout.strip()), (0, ""))
            for cwd, command in ((self.root, "python3 scripts/link.py"),
                                 (self.root, "python3 scripts/out.py"),
                                 (self.root, "python3 scripts/missing.py"),
                                 (self.linked, "python3 scripts/ok.py"),
                                 (self.bare, "python3 scripts/ok.py")):
                with self.subTest(cwd=cwd.name, command=command):
                    result = run_script("adapter_claude.py", claude_payload(
                        command, agent_type="reviewer", cwd=cwd))
                    self.assertEqual(result.returncode, 2)
                    self.assertIn("allowlist", result.stderr)

    def test_the_hook_checks_a_direct_entry_as_it_checks_the_python3_form(self):
        # #331, template ADR 0023: an entry whose command word is a repository path.
        config = {"review_commands": ["scripts/ok.py *", "scripts/link.py", "scripts/out.py",
                                      "scripts/dir.py", "scripts/missing.py"]}
        with mock.patch.object(policy, "load_config", return_value=config):
            result = run_script("adapter_claude.py", claude_payload(
                "scripts/ok.py x", agent_type="reviewer", cwd=self.root))
            self.assertEqual((result.returncode, result.stdout.strip()), (0, ""))
            for cwd, command in ((self.root, "scripts/link.py"),
                                 (self.root, "scripts/out.py"),
                                 (self.root, "scripts/dir.py"),
                                 (self.root, "scripts/missing.py"),
                                 (self.linked, "scripts/ok.py x"),
                                 (self.bare, "scripts/ok.py x")):
                with self.subTest(cwd=cwd.name, command=command):
                    result = run_script("adapter_claude.py", claude_payload(
                        command, agent_type="reviewer", cwd=cwd))
                    self.assertEqual(result.returncode, 2)
                    self.assertIn("allowlist", result.stderr)


class VerdictRecordTest(unittest.TestCase):
    """The Claude adapter records the verdicts a reviewer posts (template ADR 0014, #111)."""

    VERDICT = "Findings: none.\n\nREVIEW-VERDICT: APPROVE\nREVIEWED-HEAD: abc1234def56\n"
    POST = "gh pr comment 3 --body-file verdict.md"

    def checkout(self, git=True):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        if git:
            subprocess.run(["git", "init", "-q", str(tmp)], check=True)
        (tmp / "verdict.md").write_text(self.VERDICT)
        return tmp

    def records(self, checkout):
        path = checkout / ".git" / "agents" / "verdicts.jsonl"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def test_a_reviewer_verdict_is_posted_and_recorded(self):
        tmp = self.checkout()
        result = run_script("adapter_claude.py", claude_payload(self.POST, agent_type="reviewer", cwd=tmp))
        self.assertEqual((result.returncode, result.stdout.strip()), (0, ""), result.stderr)
        [record] = self.records(tmp)
        self.assertEqual((record["verdict"], record["head"], record["agent_type"], record["agent_id"]),
                         ("APPROVE", "abc1234def56", "reviewer", "reviewer-1"))
        self.assertTrue(record["time"])

    def test_other_agents_are_denied_and_nothing_is_recorded(self):
        tmp = self.checkout()
        for agent in (None, "implementer"):
            with self.subTest(agent=agent):
                result = run_script("adapter_claude.py", claude_payload(self.POST, agent_type=agent, cwd=tmp))
                self.assertEqual(result.returncode, 2)
                self.assertIn("REVIEW-VERDICT", result.stderr)
        self.assertEqual(self.records(tmp), [])

    def test_commands_without_a_verdict_record_nothing(self):
        tmp = self.checkout()
        result = run_script("adapter_claude.py", claude_payload("gh pr view 3", agent_type="reviewer", cwd=tmp))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.records(tmp), [])

    def test_a_verdict_posted_with_a_literal_absolute_path_is_recorded(self):
        tmp = self.checkout()
        post = f"gh pr comment 3 --body-file {tmp / 'verdict.md'}"
        result = run_script("adapter_claude.py", claude_payload(post, agent_type="reviewer", cwd=tmp))
        self.assertEqual((result.returncode, result.stdout.strip()), (0, ""), result.stderr)
        [record] = self.records(tmp)
        self.assertEqual((record["verdict"], record["head"]), ("APPROVE", "abc1234def56"))

    def test_attached_body_file_forms_are_read_and_recorded(self):
        # #152 round 1: the hook reads the file of every form gh accepts, and records it.
        tmp = self.checkout()
        for post in [f"gh pr comment 3 -F{tmp / 'verdict.md'}",
                     f"gh pr comment 3 --body-file={tmp / 'verdict.md'}"]:
            with self.subTest(post=post):
                for agent in (None, "implementer"):
                    result = run_script("adapter_claude.py",
                                        claude_payload(post, agent_type=agent, cwd=tmp))
                    self.assertEqual(result.returncode, 2)
                    self.assertIn("REVIEW-VERDICT", result.stderr)
                result = run_script("adapter_claude.py",
                                    claude_payload(post, agent_type="reviewer", cwd=tmp))
                self.assertEqual((result.returncode, result.stdout.strip()), (0, ""), result.stderr)
        self.assertEqual([(r["verdict"], r["head"]) for r in self.records(tmp)],
                         [("APPROVE", "abc1234def56")] * 2)

    def test_editor_and_api_bodies_are_denied_and_nothing_is_recorded(self):
        # #152 round 1: the editor writes the body, and GitHub decodes JSON escapes.
        tmp = self.checkout()
        (tmp / "verdict.json").write_text(json.dumps({"body": self.VERDICT}))
        for agent in (None, "implementer", "reviewer"):
            for post in ['GH_EDITOR="cp verdict.md" gh pr comment 3 -e',
                         "gh issue comment 3 --editor",
                         f"gh api repos/o/r/issues/3/comments --input {tmp / 'verdict.json'}",
                         f"gh api repos/o/r/issues/3/comments -F body=@{tmp / 'verdict.md'}"]:
                with self.subTest(agent=agent, post=post):
                    result = run_script("adapter_claude.py",
                                        claude_payload(post, agent_type=agent, cwd=tmp))
                    self.assertEqual(result.returncode, 2)
        self.assertEqual(self.records(tmp), [])

    def test_hidden_bodies_are_denied_and_nothing_is_recorded(self):
        # #150: the hook cannot read these bodies, so it denies them for every caller.
        tmp = self.checkout()
        (tmp / "stdin.md").symlink_to("/dev/stdin")
        for agent in (None, "implementer", "reviewer"):
            for post in ['gh pr comment 3 --body-file "$PWD/verdict.md"',
                         "gh pr comment 3 --body-file ~/verdict.md",
                         "cat verdict.md | gh pr comment 3 --body-file -",
                         'gh pr comment 3 --body "$(cat verdict.md)"',
                         "gh pr comment 3 --body-file missing.md",
                         "gh pr comment 3 --body-file stdin.md < verdict.md"]:
                with self.subTest(agent=agent, post=post):
                    result = run_script("adapter_claude.py",
                                        claude_payload(post, agent_type=agent, cwd=tmp))
                    self.assertEqual(result.returncode, 2)
                    self.assertIn("literal absolute path", result.stderr)
        self.assertEqual(self.records(tmp), [])

    def test_a_verdict_that_cannot_be_recorded_fails_closed(self):
        tmp = self.checkout(git=False)
        result = run_script("adapter_claude.py", claude_payload(self.POST, agent_type="reviewer", cwd=tmp))
        self.assertEqual(result.returncode, 2)
        self.assertIn("failing closed", result.stderr)

    def bounded_post(self, tmp):
        """Post the verdict through the adapter as a real process that must answer in 5 s."""
        try:
            return subprocess.run([sys.executable,
                                   str(policy_isolation.policy_copy() / "adapter_claude.py")],
                                  input=claude_payload(self.POST, agent_type="reviewer", cwd=tmp),
                                  capture_output=True, text=True, cwd=tmp, timeout=5)
        except subprocess.TimeoutExpired:
            self.fail("adapter_claude.py did not answer within 5 s")

    def test_a_fifo_at_the_verdict_record_answers_at_once(self):
        # #605: a plain open() for writing waits on a FIFO until the hook's timeout, and a hook
        # past its timeout does not block. The post is blocked at once, as any unrecorded one.
        tmp = self.checkout()
        (tmp / ".git" / "agents").mkdir()
        os.mkfifo(tmp / ".git" / policy.VERDICT_RECORD)
        result = self.bounded_post(tmp)
        self.assertEqual(result.returncode, 2)
        self.assertIn("failing closed", result.stderr)

    def test_a_linked_verdict_record_is_not_written_through(self):
        # #605: a symbolic link at the record, or at its directory, or a hard link to a file
        # elsewhere: nothing is written to the other file, and the post is blocked.
        outside = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, outside)
        victim = outside / "victim"
        for link in ("symlink", "directory", "hardlink"):
            with self.subTest(link=link):
                victim.write_text("")
                tmp = self.checkout()
                agents = tmp / ".git" / "agents"
                if link == "directory":
                    agents.symlink_to(outside, target_is_directory=True)
                    victim = outside / Path(policy.VERDICT_RECORD).name
                    victim.write_text("")
                else:
                    agents.mkdir()
                    target = tmp / ".git" / policy.VERDICT_RECORD
                    if link == "symlink":
                        target.symlink_to(victim)
                    else:
                        try:
                            os.link(victim, target)
                        except OSError as exc:  # another file system
                            self.skipTest(f"no hard link here: {exc}")
                result = self.bounded_post(tmp)
                self.assertEqual(result.returncode, 2)
                self.assertEqual(victim.read_text(), "")
                victim = outside / "victim"

    def test_a_blocked_verdict_post_names_the_record_path(self):
        # #629: a FIFO (ENXIO) or a symbolic link (ELOOP) at the record gave a bare OSError;
        # the block names the record's absolute path instead, and still fails closed.
        outside = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, outside)
        for kind in ("fifo", "symlink", "hardlink"):
            with self.subTest(kind=kind):
                tmp = self.checkout()
                (tmp / ".git" / "agents").mkdir()
                target = tmp / ".git" / policy.VERDICT_RECORD
                if kind == "fifo":
                    os.mkfifo(target)
                elif kind == "symlink":
                    target.symlink_to(outside / "victim")
                else:
                    (outside / "linked").write_text("")
                    try:
                        os.link(outside / "linked", target)
                    except OSError as exc:  # another file system
                        self.skipTest(f"no hard link here: {exc}")
                result = self.bounded_post(tmp)
                self.assertEqual(result.returncode, 2)
                self.assertIn("failing closed", result.stderr)
                expected = (tmp / ".git").resolve() / policy.VERDICT_RECORD
                self.assertIn(str(expected), result.stderr)
                self.assertNotIn("OSError(", result.stderr)

    def test_the_merge_helper_reads_the_recorded_verdict(self):
        # The record keeps its path and format: scripts/agent_merge.py accepts the verdict.
        import importlib.util
        spec = importlib.util.spec_from_file_location("agent_merge_605",
                                                      REPO_ROOT / "scripts" / "agent_merge.py")
        agent_merge = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(agent_merge)
        tmp = self.checkout()
        result = run_script("adapter_claude.py", claude_payload(self.POST, agent_type="reviewer", cwd=tmp))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(agent_merge.VERDICT_RECORD, policy.VERDICT_RECORD)
        record = agent_merge.verdict_record(tmp / ".git" / agent_merge.VERDICT_RECORD)
        self.assertTrue(agent_merge.is_recorded("APPROVE", "abc1234def56", record))


class EvaluationBudgetTest(unittest.TestCase):
    """Each adapter denies a command the policy cannot judge within its time budget: a hook
    that runs past its timeout does not block the command."""

    def setUp(self):
        import adapter_agy
        import adapter_claude
        self.adapters = {"claude": adapter_claude, "agy": adapter_agy}
        saved = (policy.evaluate, policy.EVALUATION_BUDGET)
        self.addCleanup(self.restore, saved)

    @staticmethod
    def restore(saved):
        policy.evaluate, policy.EVALUATION_BUDGET = saved

    def run_adapter(self, name, stdin):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch("sys.stdin", io.StringIO(stdin)), \
                mock.patch("sys.stdout", out), mock.patch("sys.stderr", err):
            code = self.adapters[name].main()
        return code, out.getvalue(), err.getvalue()

    def test_an_evaluation_past_the_budget_is_denied(self):
        def slow(*args, **kwargs):
            time.sleep(2)
            return policy.Decision("allow")
        policy.evaluate, policy.EVALUATION_BUDGET = slow, 0.2
        start = time.monotonic()
        code, _, err = self.run_adapter("claude", claude_payload("git status"))
        self.assertEqual(code, 2)
        self.assertIn("too complex for the policy to judge in time", err)
        code, out, _ = self.run_adapter("agy", agy_payload("git status"))
        self.assertEqual(json.loads(out)["decision"], "deny")
        self.assertIn("too complex for the policy to judge in time", json.loads(out)["reason"])
        self.assertLess(time.monotonic() - start, 1.5)

    def test_an_evaluation_within_the_budget_decides(self):
        policy.evaluate = lambda *args, **kwargs: policy.Decision("ask", "gate")
        code, out, _ = self.run_adapter("claude", claude_payload("git status"))
        self.assertEqual((code, json.loads(out)["hookSpecificOutput"]["permissionDecision"]),
                         (0, "ask"))
        code, out, _ = self.run_adapter("agy", agy_payload("git status"))
        self.assertEqual(json.loads(out)["decision"], "force_ask")

    def test_an_error_in_the_evaluation_still_fails_closed(self):
        def broken(*args, **kwargs):
            raise RecursionError("deep")
        policy.evaluate = broken
        self.assertEqual(self.run_adapter("claude", claude_payload("git status"))[0], 2)
        out = self.run_adapter("agy", agy_payload("git status"))[1]
        self.assertEqual(json.loads(out)["decision"], "deny")

    def test_the_budget_is_well_under_each_hook_timeout(self):
        claude = json.loads((REPO_ROOT / ".claude" / "settings.json").read_text())
        agy = json.loads((REPO_ROOT / ".agents" / "hooks.json").read_text())
        timeouts = [h["timeout"] for e in claude["hooks"]["PreToolUse"] for h in e["hooks"]]
        timeouts += [h["timeout"] for e in agy["command-policy"]["PreToolUse"] for h in e["hooks"]]
        self.assertTrue(timeouts)
        for timeout in timeouts:
            self.assertGreaterEqual(timeout, 2 * policy.EVALUATION_BUDGET)


class ProjectPolicyFailureTest(unittest.TestCase):
    def test_a_broken_project_policy_fails_closed_in_both_adapters(self):
        # A copy of the policy directory with a broken project_policy.py (template ADR 0009).
        with tempfile.TemporaryDirectory() as tmp:
            copy = Path(tmp) / "policy"
            copy.mkdir()
            for name in ("policy.py", "adapter_claude.py", "adapter_agy.py"):
                (copy / name).write_text((POLICY_DIR / name).read_text())
            (copy / "project_policy.py").write_text("this is not python\n")
            claude = {"tool_name": "Bash", "tool_input": {"command": "git status"}, "cwd": tmp}
            result = subprocess.run([sys.executable, str(copy / "adapter_claude.py")],
                                    input=json.dumps(claude), capture_output=True, text=True,
                                    timeout=60, check=False)
            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
            agy = {"toolCall": {"name": "run_command", "args": {"CommandLine": "git status"}},
                   "workspacePaths": [tmp]}
            result = subprocess.run([sys.executable, str(copy / "adapter_agy.py")],
                                    input=json.dumps(agy), capture_output=True, text=True,
                                    timeout=60, check=False)
            # The Antigravity contract: the decision is JSON on stdout.
            self.assertEqual(json.loads(result.stdout)["decision"], "deny", result.stdout)


def file_tool_payload(path, tool="Write", agent_type=None, cwd=REPO_ROOT, **extra):
    """A PreToolUse payload for a Claude Code file tool (template ADR 0068)."""
    key = "notebook_path" if tool == "NotebookEdit" else "file_path"
    tool_input = {key: str(path)}
    tool_input.update({"Write": {"content": "text"},
                       "Edit": {"old_string": "a", "new_string": "b"},
                       "MultiEdit": {"edits": [{"old_string": "a", "new_string": "b"}]},
                       "NotebookEdit": {"new_source": "x"}}.get(tool, {}))
    payload = {"hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": tool_input,
               "cwd": str(cwd), **extra}
    if agent_type:
        payload["agent_type"] = agent_type
        payload["agent_id"] = f"{agent_type}-1"
    return json.dumps(payload)


class ClaudeFileToolTest(unittest.TestCase):
    """Edit, Write and NotebookEdit calls are judged by the policy (#946, template ADR 0068)."""

    PROTECTED = (".git/hooks/pre-commit", ".git/config", ".git", "sub/.GIT/info/exclude",
                 ".agents/state/agent_records.jsonl", ".agents/state/launches/x.json",
                 ".claude/settings.json", ".claude/settings.local.json",
                 ".agents/hooks.json", ".cursor/hooks.json", ".grok/hooks/policy.json")

    def run_file_tool(self, path, tool="Write", agent_type=None, **extra):
        return run_script("adapter_claude.py",
                          file_tool_payload(path, tool, agent_type, **extra))

    def test_settings_route_file_tools_to_the_adapter(self):
        entries = json.loads((REPO_ROOT / ".claude" / "settings.json").read_text())["hooks"][
            "PreToolUse"]
        bash = next(e for e in entries if e["matcher"] == "Bash")
        files = next(e for e in entries
                     if any("file-tools" in h["command"] for h in e.get("hooks", [])))
        command = files["hooks"][0]["command"]
        self.assertIn("$CLAUDE_PROJECT_DIR/.agents/policy/adapter_claude.py", command)
        self.assertEqual(files["hooks"][0]["timeout"], 10)
        # A command of its own: the installer merges a hook whose command it does not know.
        self.assertNotIn(command, [h["command"] for h in bash["hooks"]])
        self.assertEqual(files["matcher"], "Edit|Write|NotebookEdit|MultiEdit")

    def test_subagent_writes_to_protected_targets_are_denied(self):
        for tool in ("Write", "Edit", "NotebookEdit", "MultiEdit"):
            for rel in self.PROTECTED:
                with self.subTest(tool=tool, path=rel):
                    result = self.run_file_tool(REPO_ROOT / rel, tool, "implementer")
                    self.assertEqual(result.returncode, 2, result.stdout)
                    self.assertIn("Blocked by repository policy", result.stderr)
                    self.assertIn("template ADR 0068", result.stderr)

    def test_matcher_routes_multiedit(self):
        # MultiEdit is matched by the shipped .claude/settings.json matcher (#1013, template ADR 0068).
        entries = json.loads((REPO_ROOT / ".claude" / "settings.json").read_text())["hooks"][
            "PreToolUse"]
        file_cmd = 'python3 "$CLAUDE_PROJECT_DIR/.agents/policy/adapter_claude.py" file-tools'
        files = next(e for e in entries
                     if any(h["command"] == file_cmd for h in e.get("hooks", [])))
        matcher = files["matcher"]
        for tool in ("Write", "Edit", "NotebookEdit", "MultiEdit"):
            self.assertIsNotNone(re.fullmatch(matcher, tool), f"{tool} does not match {matcher}")
        result = self.run_file_tool(REPO_ROOT / ".claude" / "settings.json", "MultiEdit",
                                    "implementer")
        self.assertEqual(result.returncode, 2, result.stdout)
        self.assertIn("Blocked by repository policy", result.stderr)
        self.assertIn("template ADR 0068", result.stderr)

    @unittest.skipUnless((REPO_ROOT / "scripts" / "install_migrations.json").exists(),
                         "install_migrations.json is not installed into projects")
    def test_the_migrations_table_names_the_file_tool_matcher(self):
        table = json.loads((REPO_ROOT / "scripts" / "install_migrations.json").read_text())
        self.assertEqual(table["claude_hooks"]["path"], ".claude/settings.json")
        self.assertEqual(table["claude_hooks"]["matcher"], "Edit|Write|NotebookEdit|MultiEdit")

    def test_a_dot_dot_path_is_judged_where_it_lands(self):
        result = self.run_file_tool(f"{REPO_ROOT}/docs/../.git/config", agent_type="implementer")
        self.assertEqual(result.returncode, 2)
        result = self.run_file_tool(f"{REPO_ROOT}/.git/../docs/x.md", agent_type="implementer")
        self.assertEqual((result.returncode, result.stdout.strip()), (0, ""))

    def test_a_symlink_into_the_git_directory_is_judged_by_its_target(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / ".git").mkdir()
            (Path(tmp) / ".git" / "config").write_text("")
            (Path(tmp) / "link").symlink_to(Path(tmp) / ".git")
            result = run_script("adapter_claude.py", file_tool_payload(
                Path(tmp) / "link" / "config", agent_type="implementer", cwd=tmp))
            self.assertEqual(result.returncode, 2, result.stdout)

    def test_a_read_only_agent_may_not_write_any_file(self):
        result = self.run_file_tool(REPO_ROOT / "docs" / "notes.md", "Edit", "reviewer")
        self.assertEqual(result.returncode, 2)
        self.assertIn("read-only", result.stderr)

    def test_ordinary_writes_have_no_objection(self):
        # Text naming the launcher goes through a file tool (template ADR 0063).
        payload = json.loads(file_tool_payload(
            REPO_ROOT / "docs" / "drafts" / "prs" / "pr_x.md", agent_type="implementer"))
        payload["tool_input"]["content"] = "Run python3 scripts/agent_launch.py --role reviewer"
        for stdin in (json.dumps(payload),
                      file_tool_payload(REPO_ROOT / ".agents" / "policy" / "policy.py", "Edit",
                                        "implementer"),
                      file_tool_payload(REPO_ROOT / "README.md"),
                      file_tool_payload(REPO_ROOT / "README.md", "MultiEdit", "implementer"),
                      file_tool_payload(REPO_ROOT / "nb.ipynb", "NotebookEdit", "implementer"),
                      file_tool_payload(REPO_ROOT / ".gitignore", "Edit", "implementer"),
                      file_tool_payload(REPO_ROOT / ".agents" / "statement.md", "Edit",
                                        "implementer")):
            with self.subTest(stdin=stdin):
                result = run_script("adapter_claude.py", stdin)
                self.assertEqual((result.returncode, result.stdout.strip()), (0, ""))

    def test_the_main_session_is_asked_before_a_protected_write(self):
        for rel in (".git/config", ".claude/settings.json", ".agents/state/x.jsonl"):
            with self.subTest(path=rel):
                result = self.run_file_tool(REPO_ROOT / rel)
                self.assertEqual(result.returncode, 0)
                out = json.loads(result.stdout)["hookSpecificOutput"]
                self.assertEqual(out["permissionDecision"], "ask")
                self.assertIn("template ADR 0068", out["permissionDecisionReason"])

    def test_unreadable_input_fails_closed(self):
        for stdin in ("{bad", "", json.dumps({"tool_name": "Write"}),
                      json.dumps({"tool_name": "Edit", "tool_input": {}}),
                      json.dumps({"tool_name": "MultiEdit", "tool_input": {}}),
                      json.dumps({"tool_name": "MultiEdit",
                                  "tool_input": {"edits": [{"old_string": "a",
                                                            "new_string": "b"}]}}),
                      json.dumps({"tool_name": "NotebookEdit",
                                  "tool_input": {"file_path": 3}})):
            with self.subTest(stdin=stdin):
                result = run_script("adapter_claude.py", stdin)
                self.assertEqual(result.returncode, 2, result.stdout)

    def test_a_policy_error_fails_closed(self):
        import adapter_claude
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(policy, "evaluate_file_write", side_effect=RuntimeError("x"),
                               create=True), \
                mock.patch("sys.stdin", io.StringIO(file_tool_payload(REPO_ROOT / "README.md"))), \
                mock.patch("sys.stdout", out), mock.patch("sys.stderr", err):
            self.assertEqual(adapter_claude.main(), 2)
        self.assertIn("failing closed", err.getvalue())

    def test_the_real_hook_denies_end_to_end(self):
        result = run_script("adapter_claude.py",
                            file_tool_payload(REPO_ROOT / ".git" / "config",
                                              agent_type="implementer"), in_process=False)
        self.assertEqual(result.returncode, 2)

    def test_a_payload_with_a_cursor_version_is_judged_like_any_other(self):
        # #1390: Cursor support and its native adapter are gone, so no payload field lets a
        # file tool past this hook.
        result = self.run_file_tool(REPO_ROOT / ".git" / "config", "Write",
                                    agent_type="implementer", cursor_version="1.7")
        self.assertEqual(result.returncode, 2, result.stdout)

    def test_the_judge_entry_point(self):
        judge = policy.evaluate_file_write
        self.assertEqual(judge("Write", "/r/.git/config", {}, agent="implementer").action, "deny")
        self.assertEqual(judge("Write", "/r/.git/config", {}).action, "ask")
        self.assertEqual(judge("Write", "/r/src/a.py", {}).action, "allow")
        self.assertEqual(judge("Write", "/r/src/a.py", {}, agent="implementer").action, "allow")
        self.assertEqual(judge("Write", "/r/src/a.py", {"read_only_agents": ["auditor"]},
                               agent="auditor").action, "deny")
        self.assertEqual(judge("Write", "/r/src/a.py", {}, agent="reviewer").action, "deny")
        self.assertEqual(judge("Write", "rel/.agents/state/r.jsonl", {},
                               agent="implementer").action, "deny")
        self.assertEqual(judge("Write", "/r/.agents/policy/policy.py", {},
                               agent="implementer").action, "deny")
        self.assertEqual(judge("Write", ".agents/policy/policy.py", {},
                               agent="implementer").action, "allow")

    def test_file_tool_writes_to_main_checkout_policy_are_denied_from_worktree(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            main = root / "main"
            main.mkdir()
            subprocess.run(["git", "init", "-q", "-b", "main", str(main)], check=True)
            subprocess.run(["git", "-C", str(main), "config", "user.name", "Tester"], check=True)
            subprocess.run(["git", "-C", str(main), "config", "user.email", "tester@example.com"],
                           check=True)
            subprocess.run(["git", "-C", str(main), "commit", "-q", "--allow-empty", "-m", "init"],
                           check=True)
            worktree = root / "wt"
            subprocess.run(["git", "-C", str(main), "worktree", "add", "-q", "-b", "ticket",
                            str(worktree)], check=True)

            (main / ".agents" / "policy").mkdir(parents=True)
            (main / ".agents" / "policy" / "policy.py").write_text("# main\n")
            (worktree / ".agents" / "policy").mkdir(parents=True)
            (worktree / ".agents" / "policy" / "policy.py").write_text("# wt\n")

            judge = policy.evaluate_file_write
            self.assertEqual(
                judge("Write", str(main / ".agents" / "policy" / "policy.py"),
                      {}, agent="implementer", cwd=str(worktree)).action,
                "deny",
            )
            self.assertEqual(
                judge("Write", str(worktree / ".agents" / "policy" / "policy.py"),
                      {}, agent="implementer", cwd=str(worktree)).action,
                "allow",
            )
            self.assertEqual(
                judge("Write", ".agents/policy/policy.py",
                      {}, agent="implementer", cwd=str(worktree)).action,
                "allow",
            )

            payload_main = file_tool_payload(
                str(main / ".agents" / "policy" / "policy.py"), "Edit", "implementer",
                cwd=str(worktree))
            result_main = run_script("adapter_claude.py", payload_main, cwd=main)
            self.assertEqual(result_main.returncode, 2)
            self.assertIn("template ADR 0068", result_main.stderr)

            payload_main_rel = file_tool_payload(
                "../main/.agents/policy/policy.py", "Edit", "implementer",
                cwd=str(worktree))
            result_main_rel = run_script("adapter_claude.py", payload_main_rel, cwd=main)
            self.assertEqual(result_main_rel.returncode, 2)
            self.assertIn("template ADR 0068", result_main_rel.stderr)

            payload_wt_abs = file_tool_payload(
                str(worktree / ".agents" / "policy" / "policy.py"), "Edit", "implementer",
                cwd=str(worktree))
            result_wt_abs = run_script("adapter_claude.py", payload_wt_abs, cwd=main)
            self.assertEqual((result_wt_abs.returncode, result_wt_abs.stdout.strip()), (0, ""))

            payload_wt_rel = file_tool_payload(
                ".agents/policy/policy.py", "Edit", "implementer", cwd=str(worktree))
            result_wt_rel = run_script("adapter_claude.py", payload_wt_rel, cwd=main)
            self.assertEqual((result_wt_rel.returncode, result_wt_rel.stdout.strip()), (0, ""))

            # Shell writes targeting main checkout policy from worktree are denied even when
            # the hook process cwd is main (Claude) or main/.agents (Antigravity).
            shell_main = claude_payload(
                f"echo x > {main}/.agents/policy/policy.py",
                tool="Bash", agent_type="implementer", cwd=str(worktree))
            res_shell_main = run_script("adapter_claude.py", shell_main, cwd=main)
            self.assertEqual(res_shell_main.returncode, 2)
            self.assertIn("template ADR 0068", res_shell_main.stderr)

            shell_main_rel = claude_payload(
                "echo x > ../main/.agents/policy/policy.py",
                tool="Bash", agent_type="implementer", cwd=str(worktree))
            res_shell_main_rel = run_script("adapter_claude.py", shell_main_rel, cwd=main)
            self.assertEqual(res_shell_main_rel.returncode, 2)
            self.assertIn("template ADR 0068", res_shell_main_rel.stderr)

            shell_wt = claude_payload(
                "echo x > .agents/policy/policy.py",
                tool="Bash", agent_type="implementer", cwd=str(worktree))
            res_shell_wt = run_script("adapter_claude.py", shell_wt, cwd=main)
            self.assertEqual((res_shell_wt.returncode, res_shell_wt.stdout.strip()), (0, ""))

            import role_binding
            launch_id = "ab" * 8
            launch_path = main / ".git" / policy.LAUNCH_RECORD
            launch_path.parent.mkdir(parents=True, exist_ok=True)
            launch_path.write_text(json.dumps({
                "id": launch_id, "role": "implementer", "pr": 3, "base": "dev",
                "head_at_start": "abc1234", "worktree": str(worktree),
                "launcher_pid": os.getpid(), "time": "2026-11-20T00:00:00Z",
            }) + "\n", encoding="utf-8")
            agy_env = {k: v for k, v in os.environ.items()
                       if k not in ("AGENT_ROLE", "AGENT_LAUNCH_ID", "AGENTS_HOOK_ROOT")}
            agy_env.update(AGENT_ROLE="implementer", AGENT_LAUNCH_ID=launch_id,
                           AGENTS_HOOK_ROOT=str(REPO_ROOT))
            with mock.patch.object(role_binding, "_pid_alive", return_value=True), \
                 mock.patch.object(role_binding, "ancestors", return_value={os.getpid()}):
                for cmd in (f"echo x > {main}/.agents/policy/policy.py",
                            "echo x > ../main/.agents/policy/policy.py"):
                    agy_in = json.dumps({
                        "toolCall": {"name": "run_command",
                                     "args": {"CommandLine": cmd, "Cwd": str(worktree)}},
                        "stepIdx": 0,
                        "workspacePaths": [str(worktree)],
                    })
                    res_agy = run_script("adapter_agy.py", agy_in,
                                         cwd=main / ".agents", env=agy_env)
                    out_agy = json.loads(res_agy.stdout)
                    self.assertEqual(out_agy["decision"], "deny")
                    self.assertIn("template ADR 0068", out_agy["reason"])

                agy_wt_in = json.dumps({
                    "toolCall": {"name": "run_command",
                                 "args": {"CommandLine": "echo x > .agents/policy/policy.py",
                                          "Cwd": str(worktree)}},
                    "stepIdx": 0,
                    "workspacePaths": [str(worktree)],
                })
                res_agy_wt = run_script("adapter_agy.py", agy_wt_in,
                                        cwd=main / ".agents", env=agy_env)
                self.assertEqual(json.loads(res_agy_wt.stdout)["decision"], "ask")

    @staticmethod
    def protected_tree(root):
        """A checkout under `root` holding a protected file of each kind (#1403)."""
        for rel in (".git/config", ".claude/settings.json", ".grok/hooks/policy.json",
                    ".agents/state/records.jsonl", ".agents/policy/policy.py"):
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            (root / rel).write_text("x\n", encoding="utf-8")

    def test_a_directory_delete_is_judged_as_a_write_of_the_protected_path_it_holds(self):
        # #1403 AC1: a directory that is or holds a protected path is denied to a subagent and
        # asked of the main session, with a reason naming the protected path it holds.
        judge = policy.evaluate_file_write
        with tempfile.TemporaryDirectory() as tmp:
            outside = Path(tmp).resolve()
            root = outside / "repo"
            self.protected_tree(root)
            holder = outside / "holder"
            (holder / ".agents" / "state").mkdir(parents=True)
            cases = ((root / ".claude", root / ".claude" / "settings.json"),
                     (root / ".grok", root / ".grok" / "hooks"),
                     (root / ".agents", root / ".agents" / "policy"),
                     (root / ".agents" / "state", root / ".agents" / "state"),
                     (root / ".agents" / "policy", root / ".agents" / "policy"),
                     (root, root / ".git"),
                     (holder, holder / ".agents" / "state"),
                     (outside, holder / ".agents" / "state"))
            for directory, held in cases:
                with self.subTest(directory=directory):
                    denied = judge("Delete", str(directory), {}, agent="implementer",
                                   cwd=str(outside))
                    self.assertEqual(denied.action, "deny", denied.reason)
                    self.assertIn(str(held), denied.reason)
                    asked = judge("Delete", str(directory), {}, cwd=str(outside))
                    self.assertEqual(asked.action, "ask", asked.reason)
                    self.assertIn(str(held), asked.reason)
            relative = judge("Delete", "repo/.claude", {}, agent="implementer",
                             cwd=str(outside))
            self.assertEqual(relative.action, "deny", relative.reason)
            self.assertIn("settings.json", relative.reason)

    def test_a_directory_delete_holding_no_protected_path_keeps_its_decision(self):
        # #1403 AC2: a directory holding no protected path is allowed as before: plain files, a
        # name that only starts like a protected one, a link to a protected directory (the
        # delete removes the link, not its target), and the session's own .agents/policy/.
        # The same directory is judged anew once it holds a protected file.
        judge = policy.evaluate_file_write
        with tempfile.TemporaryDirectory() as tmp:
            outside = Path(tmp).resolve()
            root = outside / "repo"
            self.protected_tree(root)
            plain = outside / "plain"
            (plain / "src").mkdir(parents=True)
            (plain / "src" / "a.py").write_text("x\n", encoding="utf-8")
            (plain / ".claude-notes").mkdir()
            (plain / ".agents" / "skills").mkdir(parents=True)
            (plain / "link").symlink_to(root / ".claude")
            own = outside / "own"
            (own / ".git").mkdir(parents=True)
            (own / ".agents" / "policy").mkdir(parents=True)
            cases = ((plain, outside), (plain / "src", outside), (plain / ".agents", outside),
                     (own / ".agents", own))
            for directory, cwd in cases:
                for agent in (None, "implementer"):
                    with self.subTest(directory=directory, agent=agent):
                        decision = judge("Delete", str(directory), {}, agent=agent,
                                         cwd=str(cwd))
                        self.assertEqual(decision.action, "allow", decision.reason)
            (plain / "src" / ".claude").mkdir()
            (plain / "src" / ".claude" / "settings.json").write_text("{}\n", encoding="utf-8")
            denied = judge("Delete", str(plain), {}, agent="implementer", cwd=str(outside))
            self.assertEqual(denied.action, "deny", denied.reason)
            self.assertIn(str(plain / "src" / ".claude" / "settings.json"), denied.reason)

    @staticmethod
    def delete_decision(path, cwd, agent=None):
        """The adapter's decision on a `Delete` of `path`, both of its judgments included."""
        import adapter_claude
        payload = {"tool_name": "Delete", "tool_input": {"file_path": str(path)},
                   "cwd": str(cwd)}
        if agent:
            payload["agent_type"] = agent
        return adapter_claude.file_tool_decision(payload, {})[0]

    def test_a_directory_delete_holding_a_custom_grok_home_is_denied(self):
        # #1543 AC2: a directory that holds a `$GROK_HOME` outside `.grok/`, or is that home,
        # is judged as a write of the Grok home, naming it; one holding no Grok home keeps
        # its decision. A home named through a link is found where it resolves.
        with tempfile.TemporaryDirectory() as tmp:
            outside = Path(tmp).resolve()
            home = outside / "tools" / "state" / "grok-home"
            (home / "sessions").mkdir(parents=True)
            (home / "config.toml").write_text("x\n", encoding="utf-8")
            plain = outside / "plain"
            (plain / "grok-home").mkdir(parents=True)
            (outside / "alias").symlink_to(home)
            for env_home in (home, outside / "alias"):
                with mock.patch.dict(os.environ, {"GROK_HOME": str(env_home)}):
                    for directory in (outside / "tools", outside / "tools" / "state", home,
                                      "tools"):
                        for agent, action in (("implementer", "deny"), (None, "ask")):
                            with self.subTest(home=env_home, directory=directory,
                                              agent=agent):
                                decision = self.delete_decision(directory, outside, agent)
                                self.assertEqual(decision.action, action, decision.reason)
                                self.assertIn("$GROK_HOME", decision.reason)
                                if directory != home:
                                    self.assertIn("grok-home", decision.reason)
                    for directory in (plain, home / "sessions"):
                        for agent in (None, "implementer"):
                            with self.subTest(home=env_home, directory=directory,
                                              agent=agent):
                                decision = self.delete_decision(directory, outside, agent)
                                self.assertEqual(decision.action, "allow", decision.reason)
            with mock.patch.dict(os.environ, {"GROK_HOME": ""}):
                decision = self.delete_decision(outside / "tools", outside, "implementer")
                self.assertEqual(decision.action, "allow", decision.reason)

    def test_a_directory_delete_through_the_adapter_keeps_every_deny(self):
        # #1543: a directory holding the git directory or a protected path is denied to a
        # subagent and asked of the main session through both of the adapter's judgments,
        # given as its real path, as a relative path, or through a link.
        with tempfile.TemporaryDirectory() as tmp:
            outside = Path(tmp).resolve()
            root = outside / "repo"
            self.protected_tree(root)
            (outside / "link").symlink_to(root / ".claude")
            cases = ((root, root / ".git"), ("repo", ".git"),
                     (root / ".claude", root / ".claude" / "settings.json"),
                     (root / ".grok", root / ".grok" / "hooks"),
                     (root / ".agents", root / ".agents" / "policy"),
                     (outside / "link", "settings.json"))
            for directory, held in cases:
                with self.subTest(directory=directory):
                    denied = self.delete_decision(directory, outside, "implementer")
                    self.assertEqual(denied.action, "deny", denied.reason)
                    self.assertIn(str(held), denied.reason)
                    asked = self.delete_decision(directory, outside)
                    self.assertEqual(asked.action, "ask", asked.reason)

    def test_a_directory_delete_given_as_its_real_path_is_walked_once(self):
        # #1543 AC1: a directory given as its real path is judged and walked once, since the
        # second judgment would get the same arguments; given as a relative path or through
        # a link, the path as given and its real path differ, and both are still judged.
        with tempfile.TemporaryDirectory() as tmp:
            outside = Path(tmp).resolve()
            plain = outside / "plain"
            (plain / "src").mkdir(parents=True)
            (plain / "src" / "a.py").write_text("x\n", encoding="utf-8")
            (outside / "link").symlink_to(plain)
            cases = ((plain, [plain]), ("plain", [plain, plain]),
                     (outside / "link", [outside / "link", plain]))
            for directory, walks in cases:
                for agent in (None, "implementer"):
                    with self.subTest(directory=directory, agent=agent), \
                            mock.patch.object(policy, "evaluate_file_write",
                                              wraps=policy.evaluate_file_write) as judge, \
                            mock.patch.object(policy.os, "walk", wraps=os.walk) as walk:
                        decision = self.delete_decision(directory, outside, agent)
                        self.assertEqual(decision.action, "allow", decision.reason)
                        self.assertEqual(judge.call_count, len(walks))
                        self.assertEqual([call.args[0] for call in walk.call_args_list],
                                         [str(top) for top in walks])


class ClaudeConfigChangeTest(unittest.TestCase):
    """A session's change to its hook or permission settings is blocked (template ADR 0068)."""

    @staticmethod
    def payload(source):
        return json.dumps({"hook_event_name": "ConfigChange", "source": source,
                           "file_path": str(REPO_ROOT / ".claude" / "settings.json"),
                           "cwd": str(REPO_ROOT), "session_id": "s"})

    def test_settings_register_the_hook(self):
        entries = json.loads((REPO_ROOT / ".claude" / "settings.json").read_text())["hooks"][
            "ConfigChange"]
        self.assertEqual([e["matcher"] for e in entries], ["project_settings|local_settings"])
        self.assertIn("$CLAUDE_PROJECT_DIR/.agents/policy/adapter_claude.py",
                      entries[0]["hooks"][0]["command"])

    def test_project_and_local_settings_changes_are_blocked(self):
        for source in ("project_settings", "local_settings"):
            with self.subTest(source=source):
                result = run_script("adapter_claude.py", self.payload(source))
                self.assertEqual(result.returncode, 2)
                self.assertIn("template ADR 0068", result.stderr)

    def test_other_sources_pass(self):
        for source in ("skills", "user_settings", "policy_settings"):
            with self.subTest(source=source):
                result = run_script("adapter_claude.py", self.payload(source))
                self.assertEqual((result.returncode, result.stdout.strip()), (0, ""))


class AgyAdapterTest(unittest.TestCase):
    def decide(self, command, tool="run_command"):
        result = run_script("adapter_agy.py", agy_payload(command, tool))
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_staging_a_directory_is_denied_from_the_workspace(self):
        # The hook contract end to end: a real interpreter, its exit status and stdout.
        result = run_script("adapter_agy.py", agy_payload("git add .agents"), in_process=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["decision"], "deny")
        self.assertNotEqual(self.decide("git add README.md")["decision"], "deny")

    def test_an_explicit_command_cwd_takes_precedence(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "pkg").mkdir()
            payload = json.loads(agy_payload("git add pkg"))
            payload["toolCall"]["args"]["Cwd"] = tmp
            result = run_script("adapter_agy.py", json.dumps(payload))
            self.assertEqual(json.loads(result.stdout)["decision"], "deny")

    def test_decision_mapping(self):
        self.assertEqual(self.decide("docker compose down")["decision"], "deny")
        self.assertEqual(self.decide("gh pr merge 3")["decision"], "force_ask")
        self.assertEqual(self.decide("git status")["decision"], "ask")

    def test_global_options_and_keywords_do_not_hide_a_gate(self):
        self.assertEqual(self.decide("gh -R o/r pr merge 3")["decision"], "force_ask")
        self.assertEqual(self.decide("if true; then git -C . push origin main; fi")["decision"],
                         "force_ask")
        self.assertEqual(self.decide("git -C .. merge feat")["decision"], "deny")

    def test_never_grants_permission(self):
        for cmd in ["git status", "make test", "gh pr view 1", "docker compose ps"]:
            with self.subTest(cmd=cmd):
                out = self.decide(cmd)
                self.assertNotEqual(out["decision"], "allow")
                self.assertNotIn("permissionOverrides", out)

    def test_native_file_tool_rules_are_segment_anchored(self):
        for cmd in ["ls -la", "cat README.md", "cat <<EOF > f\nx\nEOF", "sed -i s/a/b/ f",
                    "cd src && ls"]:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.decide(cmd)["decision"], "deny")
        for cmd in ["git ls-files", "pytest -k 'not ls'", "git commit -m 'cat and ls'"]:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.decide(cmd)["decision"], "ask")

    def test_server_state_mocking_is_denied(self):
        self.assertEqual(self.decide('python3 -c "import server"')["decision"], "deny")

    def test_other_tools_are_neutral(self):
        self.assertEqual(self.decide("anything", tool="view_file")["decision"], "ask")

    def test_malformed_payload_fails_closed(self):
        for stdin in ["{bad", "", json.dumps({"toolCall": {"name": "run_command"}})]:
            with self.subTest(stdin=stdin):
                result = run_script("adapter_agy.py", stdin)
                self.assertEqual(json.loads(result.stdout)["decision"], "deny")


class AgyHookWiringTest(unittest.TestCase):
    """AGY's hook cwd is undocumented (observed: the directory holding hooks.json)."""

    def hook_commands(self):
        hooks = json.loads((REPO_ROOT / ".agents" / "hooks.json").read_text())
        commands = []
        for config in hooks.values():
            for entries in config.values():
                if isinstance(entries, list):
                    for entry in entries:
                        commands.extend(h["command"] for h in entry["hooks"])
        return commands

    def test_only_pre_tool_use_is_registered(self):
        hooks = json.loads((REPO_ROOT / ".agents" / "hooks.json").read_text())
        for config in hooks.values():
            self.assertNotIn("PostToolUse", config)
            self.assertEqual(config["PreToolUse"][0]["matcher"], "run_command")

    @unittest.skipUnless(
        subprocess.run(["git", "-C", str(REPO_ROOT), "rev-parse", "--is-inside-work-tree"],
                       capture_output=True, check=False).returncode == 0,
        "the Antigravity hook resolves the repository with `git rev-parse`; run inside a git work tree",
    )
    def test_command_resolves_from_repo_root_and_agents_dir(self):
        commands = self.hook_commands()
        self.assertTrue(commands)
        # A checkout holding a copy of the policy without the project's file (#1350).
        root = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, root)
        subprocess.run(["git", "init", "-q", str(root)], check=True, capture_output=True)
        copy = policy_isolation.copy_policy(root)
        for command in commands:
            for cwd in (root, root / ".agents", copy):
                with self.subTest(command=command, cwd=cwd):
                    result = subprocess.run(
                        ["sh", "-c", command], input=agy_payload("docker compose down"),
                        capture_output=True, text=True, cwd=cwd, timeout=30,
                        env=without_hook_root(),
                    )
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(json.loads(result.stdout)["decision"], "deny")

    def test_command_runs_the_copy_under_a_hook_root(self):
        # A launched role sets AGENTS_HOOK_ROOT to the main checkout: the hook run above must
        # still start the copy's adapter (#1350 AC1). The real checkout's adapter denies this
        # line too, so a stand-in that allows is what tells the two runs apart.
        with tempfile.TemporaryDirectory() as tmp:
            stub = Path(tmp, ".agents", "policy", "adapter_agy.py")
            stub.parent.mkdir(parents=True)
            stub.write_text("print('{\"decision\": \"allow\"}')\n")
            for hook_root in (str(REPO_ROOT), tmp):
                with self.subTest(hook_root=hook_root), \
                        mock.patch.dict(os.environ, {"AGENTS_HOOK_ROOT": hook_root}):
                    self.test_command_resolves_from_repo_root_and_agents_dir()

    def test_command_fails_outside_a_git_repository(self):
        with tempfile.TemporaryDirectory() as tmp:
            for command in self.hook_commands():
                result = subprocess.run(["sh", "-c", command], input="{}", capture_output=True,
                                        text=True, cwd=tmp, timeout=30, env=without_hook_root())
                self.assertNotEqual(result.returncode, 0)


class ClaudeSettingsTest(unittest.TestCase):
    def settings(self):
        return json.loads((REPO_ROOT / ".claude" / "settings.json").read_text())

    def test_hooks_use_project_dir_anchor(self):
        hooks = self.settings()["hooks"]
        self.assertEqual(hooks["PreToolUse"][0]["matcher"], "Bash")
        for event in ("PreToolUse", "Stop"):
            for entry in hooks[event]:
                for hook in entry["hooks"]:
                    self.assertIn("$CLAUDE_PROJECT_DIR", hook["command"])

    def assert_subagent_stop_extends_stop(self, hooks):
        """SubagentStop starts with the Stop hooks, in order; a project may append its own."""
        stop = [h["command"] for e in hooks["Stop"] for h in e["hooks"]]
        subagent = [h["command"] for e in hooks["SubagentStop"] for h in e["hooks"]]
        self.assertEqual(subagent[:len(stop)], stop)

    @staticmethod
    def synthetic_hooks(stop, subagent_stop):
        def event(commands):
            return [{"hooks": [{"type": "command", "command": c} for c in commands]}]
        return {"Stop": event(stop), "SubagentStop": event(subagent_stop)}

    def test_subagents_run_the_same_stop_gate(self):
        # Projects may append hooks to SubagentStop (template ADR 0009); the Stop hooks come first.
        self.assert_subagent_stop_extends_stop(self.settings()["hooks"])

    def test_subagent_stop_assertion_accepts_project_hooks_after_the_stop_hooks(self):
        for extra in ([], ["clean.py"], ["clean.py", "other.py"]):
            with self.subTest(extra=extra):
                self.assert_subagent_stop_extends_stop(
                    self.synthetic_hooks(["gate.py", "log.py"], ["gate.py", "log.py", *extra]))

    def test_subagent_stop_assertion_rejects_a_missing_or_reordered_stop_hook(self):
        for subagent in (["gate.py"], ["clean.py"], ["log.py", "gate.py"], ["clean.py", "gate.py", "log.py"]):
            with self.subTest(subagent=subagent):
                with self.assertRaises(AssertionError):
                    self.assert_subagent_stop_extends_stop(
                        self.synthetic_hooks(["gate.py", "log.py"], subagent))

    def test_worktrees_branch_from_the_current_branch(self):
        # Implementers must start from the sprint branch the Lead has checked out, not `main`.
        self.assertEqual(self.settings()["worktree"], {"baseRef": "head"})

    def test_implementer_and_reviewer_work_in_their_own_worktrees(self):
        for name in ("implementer", "reviewer"):
            with self.subTest(agent=name):
                text = (REPO_ROOT / ".claude" / "agents" / f"{name}.md").read_text()
                front = text.split("---")[1]
                self.assertIn(f"name: {name}", front)
                self.assertIn("isolation: worktree", front)
                self.assertNotIn("Co-Authored-By", text)

    @staticmethod
    def bash_prefixes(rules):
        for rule in rules:
            if rule.startswith("Bash(") and rule.endswith(")"):
                yield rule, rule[len("Bash("):-1].removesuffix(":*").removesuffix("*").strip()

    @unittest.skipUnless(
        policy.load_config().get("project_name") == "{{PROJECT_NAME}}",
        "template repository only: installed projects may add their own stricter rules",
    )
    def test_template_permission_rules_mirror_policy(self):
        """The shipped permissions.* are the fallback if the hook cannot run; they must agree."""
        permissions = self.settings()["permissions"]
        for kind in ("ask", "deny"):
            for rule, prefix in self.bash_prefixes(permissions[kind]):
                with self.subTest(rule=rule):
                    decided = policy.evaluate(prefix + " placeholder-arg", {}).action
                    expected = {"ask", "deny"} if kind == "ask" else {"deny"}
                    self.assertIn(decided, expected)

    @staticmethod
    def exempted_rules_left(config, settings):
        """Each rule in permission_exemptions still in permissions.deny or permissions.ask,
        as `permissions.<kind>: <rule>`; `scripts/install.sh --update` removes them (#1607)."""
        exempted = config.get("permission_exemptions") or []
        permissions = settings.get("permissions", {})
        return [f"permissions.{kind}: {rule}" for kind in ("deny", "ask")
                for rule in permissions.get(kind, []) if rule in exempted]

    def test_no_exempted_rule_is_left_in_permissions(self):
        """A template rule the project exempted on purpose (template ADR 0009) no longer
        denies or asks; in the template repository the list is empty."""
        left = self.exempted_rules_left(policy.load_config(REPO_ROOT / ".agents" / "config.json"),
                                        self.settings())
        self.assertEqual(left, [], "rules listed in permission_exemptions but still in "
                                   ".claude/settings.json; run scripts/install.sh --update or "
                                   "remove them: " + ", ".join(left))

    def test_exempted_rules_left_names_each_rule_still_present(self):
        settings = {"permissions": {"deny": ["Bash(a:*)", "Bash(b:*)"], "ask": ["Bash(c:*)"],
                                    "allow": ["Bash(d:*)"]}}
        config = {"permission_exemptions": ["Bash(a:*)", "Bash(c:*)", "Bash(d:*)", "Bash(z:*)"]}
        self.assertEqual(self.exempted_rules_left(config, settings),
                         ["permissions.deny: Bash(a:*)", "permissions.ask: Bash(c:*)"])
        self.assertEqual(self.exempted_rules_left({}, settings), [])

    def test_compose_and_service_forms_are_mirrored_in_permissions_deny(self):
        """The prefix forms of the #625 rules are in permissions.deny; the policy, the
        authority, judges the rest (`run` without `--no-deps`, global options, wrappers)."""
        deny = self.settings()["permissions"]["deny"]
        for form in ("docker compose watch", "docker-compose watch", "docker service update",
                     "docker service scale", "docker service rm", "docker service remove",
                     "docker service create", "docker service rollback", "docker stack deploy",
                     "docker stack rm", "docker stack remove"):
            with self.subTest(form=form):
                self.assertIn(f"Bash({form}:*)", deny)
                self.assertEqual(policy.evaluate(form + " x", {}).action, "deny")

    def test_make_forms_are_mirrored_in_permissions_deny(self):
        """The make rule's prefix forms, for make and gmake, are in permissions.deny (#1207);
        the policy, the authority, judges options, wrappers, and other targets."""
        deny = self.settings()["permissions"]["deny"]
        for program in ("make", "gmake"):
            for target in ("down", "up", "build", "restart", "clean"):
                form = f"{program} {target}"
                with self.subTest(form=form):
                    self.assertIn(f"Bash({form}:*)", deny)
                    self.assertEqual(policy.evaluate(form + " x", {}).action, "deny")

    def test_remote_ref_deletes_are_mirrored_in_permissions_ask(self):
        """The delete gate's prefix forms are in permissions.ask (#462, template ADR 0046).

        The matcher compares prefixes, so only the forms a prefix can express are listed; a
        `:<ref>` refspec would end in `:*`, which the matcher reads as its prefix marker, and
        the policy, the authority, judges it and every other form.
        """
        ask = self.settings()["permissions"]["ask"]
        for form in ("git push --delete", "git push -d", "git push origin --delete",
                     "git push origin -d", "git push --prune", "git push origin --prune",
                     "git push --mirror", "git push origin --mirror"):
            with self.subTest(form=form):
                self.assertIn(f"Bash({form}:*)", ask)
                self.assertEqual(policy.evaluate(form + " x", {}).action, "ask")

    def test_allow_rules_never_preapprove_gated_commands(self):
        """A permissions.allow rule must not cover a command the policy asks about or denies.

        It uses the project's own config and policy extension (template ADR 0009), so a command a
        project exempts on purpose, such as restarting one of its own services, may be allowed.
        """
        config = policy.load_config()
        for rule, prefix in self.bash_prefixes(self.settings()["permissions"].get("allow", [])):
            with self.subTest(rule=rule):
                self.assertEqual(policy.evaluate(prefix, config).action, "allow")


class StopGateTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        subprocess.run(["git", "init", "-q"], cwd=self.root, check=True)

    def tearDown(self):
        self._tmp.cleanup()

    def dirty(self):
        (self.root / "change.txt").write_text("x")

    def gate(self, config, payload=None):
        return gate_on_stop.run_gate(payload or {"hook_event_name": "Stop"}, self.root, config)

    def test_failing_test_command_blocks_when_tree_is_dirty(self):
        self.dirty()
        code, message = self.gate({"test_command": "echo boom; exit 3"})
        self.assertEqual(code, 2)
        self.assertIn("test_command", message)
        self.assertIn("boom", message)

    def test_lint_runs_before_tests(self):
        self.dirty()
        code, message = self.gate({"lint_command": "exit 1", "test_command": "exit 1"})
        self.assertEqual(code, 2)
        self.assertIn("lint_command", message)

    def test_passing_gates_allow_stop(self):
        self.dirty()
        self.assertEqual(self.gate({"lint_command": "true", "test_command": "true"})[0], 0)

    def test_skips_when_nothing_changed(self):
        self.assertEqual(self.gate({"test_command": "exit 1"})[0], 0)

    def test_skips_when_already_continuing_from_a_stop_hook(self):
        self.dirty()
        payload = {"hook_event_name": "Stop", "stop_hook_active": True}
        self.assertEqual(self.gate({"test_command": "exit 1"}, payload)[0], 0)

    def test_skips_placeholders_empty_and_disabled(self):
        self.dirty()
        for config in [{"test_command": "{{TEST_COMMAND}}"}, {"test_command": ""},
                       {"test_command": "exit 1", "stop_gate": False}]:
            with self.subTest(config=config):
                self.assertEqual(self.gate(config)[0], 0)

    def worktree_with_config(self, main_config, worktree_config):
        """A main checkout and a linked worktree under .claude/worktrees/, each with its config."""
        # No automatic maintenance: a detached one can write into .git during cleanup.
        git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c",
               "commit.gpgsign=false", "-c", "maintenance.auto=false"]
        (self.root / ".agents").mkdir()
        (self.root / ".agents" / "config.json").write_text(json.dumps(main_config))
        subprocess.run(git + ["add", ".agents/config.json"], cwd=self.root, check=True)
        subprocess.run(git + ["commit", "-q", "-m", "init"], cwd=self.root, check=True)
        worktree = self.root / ".claude" / "worktrees" / "ticket"
        subprocess.run(["git", "worktree", "add", "-q", "-b", "ticket", str(worktree)],
                       cwd=self.root, check=True)
        (worktree / ".agents" / "config.json").write_text(json.dumps(worktree_config))
        return worktree

    def test_a_worktree_session_gates_its_own_checkout(self):
        # In a worktree, CLAUDE_PROJECT_DIR still names the main checkout; the hook's cwd is
        # the worktree, and that is the work to check.
        worktree = self.worktree_with_config({"test_command": "true"}, {"test_command": "exit 5"})
        (worktree / "src").mkdir()
        payload = json.dumps({"hook_event_name": "Stop", "cwd": str(worktree / "src")})
        env = dict(os.environ, CLAUDE_PROJECT_DIR=str(self.root))
        result = run_script("gate_on_stop.py", payload, env=env)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("exit 5", result.stderr)

    def test_a_clean_worktree_is_not_blocked_by_the_main_checkout(self):
        worktree = self.worktree_with_config({"test_command": "exit 6"}, {"test_command": "exit 6"})
        subprocess.run(["git", "checkout", "-q", "--", ".agents/config.json"], cwd=worktree,
                       check=True)
        self.dirty()
        payload = json.dumps({"hook_event_name": "SubagentStop", "cwd": str(worktree)})
        env = dict(os.environ, CLAUDE_PROJECT_DIR=str(self.root))
        result = run_script("gate_on_stop.py", payload, env=env)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_script_entrypoint_uses_claude_project_dir(self):
        self.dirty()
        agents = self.root / ".agents"
        agents.mkdir()
        (agents / "config.json").write_text(json.dumps({"test_command": "exit 4"}))
        env = dict(os.environ, CLAUDE_PROJECT_DIR=str(self.root))
        result = run_script("gate_on_stop.py", json.dumps({"hook_event_name": "Stop"}), env=env)
        self.assertEqual(result.returncode, 2)
        self.assertIn("exit 4", result.stderr)


@unittest.skipUnless(HAS_PROC, "needs /proc (Linux)")
class SubagentProcessGuardTest(unittest.TestCase):
    """A subagent ends with no running children (#444, template ADR 0040): its stop is blocked
    once while a process whose working directory is inside its worktree still runs."""

    setUp = StopGateTest.setUp
    tearDown = StopGateTest.tearDown
    worktree_with_config = StopGateTest.worktree_with_config

    def worktree(self):
        return self.worktree_with_config({}, {})

    def child(self, cwd, seconds="57"):
        process = subprocess.Popen(["sleep", seconds], cwd=cwd)
        self.addCleanup(process.wait)
        self.addCleanup(process.terminate)
        return process

    def wait_for_exec(self, process, seconds=5):
        # Popen can return before the kernel fills the child's cmdline (#539).
        cmdline = session_guard.PROC / str(process.pid) / "cmdline"
        deadline = time.monotonic() + seconds
        while b"sleep" not in cmdline.read_bytes():
            if time.monotonic() > deadline:
                self.fail(f"{cmdline} does not hold sleep after {seconds} s")
            time.sleep(0.01)

    def stop(self, worktree, event="SubagentStop", **extra):
        payload = {"hook_event_name": event, "cwd": str(worktree), **extra}
        return gate_on_stop.run_gate(payload, worktree, {})

    def test_a_child_in_the_worktree_blocks_the_stop_once(self):
        worktree = self.worktree()
        (worktree / "src").mkdir()
        process = self.child(worktree / "src")
        self.wait_for_exec(process)
        code, message = self.stop(worktree)
        self.assertEqual(code, 2)
        self.assertIn(str(process.pid), message)
        self.assertIn("sleep 57", message)
        self.assertIn("template ADR 0040", message)
        self.assertEqual(self.stop(worktree, stop_hook_active=True), (0, ""))

    def test_no_child_passes(self):
        self.assertEqual(self.stop(self.worktree()), (0, ""))

    def test_a_process_outside_the_worktree_passes(self):
        worktree = self.worktree()
        self.child(self.root)
        self.assertEqual(self.stop(worktree), (0, ""))

    def test_the_main_session_and_the_main_checkout_are_not_guarded(self):
        # The Lead may keep a watcher running; a subagent without a worktree shares the main
        # checkout with every other session, so its processes are not its own.
        worktree = self.worktree()
        self.child(worktree)
        self.assertEqual(self.stop(worktree, event="Stop"), (0, ""))
        self.child(self.root)
        self.assertEqual(self.stop(self.root), (0, ""))

    def test_the_hook_process_and_its_parents_are_not_listed(self):
        worktree = self.worktree()
        payload = json.dumps({"hook_event_name": "SubagentStop", "cwd": str(worktree)})
        # A shell in the worktree runs the hook, as a runtime may.
        hook = f'"{sys.executable}" "{POLICY_DIR / "gate_on_stop.py"}"'
        result = subprocess.run(["bash", "-c", hook], input=payload, capture_output=True,
                                text=True, cwd=worktree, timeout=30, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_without_proc_the_guard_is_skipped(self):
        worktree = self.worktree()
        self.child(worktree)
        with mock.patch.object(session_guard, "PROC", Path(self.root) / "no-proc"):
            self.assertIsNone(session_guard.lingering_processes(worktree))
            self.assertEqual(self.stop(worktree), (0, ""))


class SubagentIgnoredOutputTest(unittest.TestCase):
    """A subagent's gitignored output survives the removal of its worktree (#581): its stop is
    blocked once while it holds a file under docs/tasks/, docs/research/, or docs/drafts/ that
    the main checkout lacks or holds otherwise."""

    setUp = StopGateTest.setUp
    tearDown = StopGateTest.tearDown
    worktree_with_config = StopGateTest.worktree_with_config

    def worktree(self):
        (self.root / ".git" / "info").mkdir(exist_ok=True)
        (self.root / ".git" / "info" / "exclude").write_text("docs/\nbuild/\n")
        return self.worktree_with_config({}, {})

    def put(self, root, name, text="x\n"):
        path = Path(root) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def stop(self, worktree, event="SubagentStop", config=None, **extra):
        payload = {"hook_event_name": event, "cwd": str(worktree), **extra}
        return gate_on_stop.run_gate(payload, worktree, config or {})

    def test_ignored_output_blocks_the_stop_once_and_is_named(self):
        worktree = self.worktree()
        self.put(worktree, "docs/research/report.md")
        self.put(worktree, "docs/tasks/plan.md")
        code, message = self.stop(worktree)
        self.assertEqual(code, 2)
        self.assertIn("docs/research/report.md", message)
        self.assertIn("docs/tasks/plan.md", message)
        self.assertIn("hand-back report", message)
        self.assertEqual(self.stop(worktree, stop_hook_active=True), (0, ""))

    def test_it_runs_when_the_stop_gate_is_off(self):
        # Like the process guard, it protects work rather than gating it on evidence.
        worktree = self.worktree()
        self.put(worktree, "docs/drafts/prs/pr_x.md")
        self.assertEqual(self.stop(worktree, config={"stop_gate": False})[0], 2)

    def test_output_the_main_checkout_holds_passes(self):
        worktree = self.worktree()
        self.put(self.root, "docs/tasks/plan.md", "same\n")
        self.put(worktree, "docs/tasks/plan.md", "same\n")
        self.assertEqual(self.stop(worktree), (0, ""))
        self.put(worktree, "docs/tasks/plan.md", "changed\n")
        self.assertIn("docs/tasks/plan.md", self.stop(worktree)[1])

    def test_other_ignored_files_the_main_session_and_the_main_checkout_pass(self):
        worktree = self.worktree()
        self.put(worktree, "build/out.txt")
        self.put(worktree, "docs/other/notes.md")
        self.assertEqual(self.stop(worktree), (0, ""))
        self.put(worktree, "docs/research/report.md")
        self.assertEqual(self.stop(worktree, event="Stop"), (0, ""))
        self.put(self.root, "docs/research/new.md")
        self.assertEqual(self.stop(self.root), (0, ""))


    def guarded_stop(self, worktree):
        """A stop with a running child and a failing test_command: both must still report.

        Without /proc the process guard is skipped, so no child is started and only the gates
        must still report."""
        (worktree / "change.txt").write_text("x")
        child = None
        if HAS_PROC:
            child = subprocess.Popen(["sleep", "57"], cwd=worktree)
            self.addCleanup(child.wait)
            self.addCleanup(child.terminate)
            cmdline = session_guard.PROC / str(child.pid) / "cmdline"
            deadline = time.monotonic() + 5
            while b"sleep" not in cmdline.read_bytes() and time.monotonic() < deadline:
                time.sleep(0.01)
        code, message = self.stop(worktree, config={"test_command": "echo boom; exit 3"})
        self.assertEqual(code, 2)
        if child is not None:
            self.assertIn(str(child.pid), message)
        self.assertIn("boom", message)
        return message

    def test_a_name_that_is_not_utf8_still_lets_the_guard_and_gates_run(self):
        worktree = self.worktree()
        (worktree / "docs" / "tasks").mkdir(parents=True)
        try:
            with open(os.path.join(os.fsencode(worktree), b"docs", b"tasks", b"caf\xe9.md"),
                      "w") as f:
                f.write("x")
        except OSError as error:
            if error.errno != errno.EILSEQ:
                raise
            self.skipTest("the file system refuses a name that is not UTF-8 (macOS APFS)")
        message = self.guarded_stop(worktree)
        self.assertIn("docs/tasks/caf", message)

    def test_an_unreadable_file_still_lets_the_guard_and_gates_run(self):
        worktree = self.worktree()
        self.put(self.root, "docs/tasks/plan.md", "same\n")
        self.put(worktree, "docs/tasks/plan.md", "same\n")
        with mock.patch.object(gate_on_stop.filecmp, "cmp", side_effect=PermissionError("denied")):
            message = self.guarded_stop(worktree)
        self.assertIn("docs/tasks/plan.md", message)

    def test_a_failure_of_the_check_is_reported_and_never_stops_the_guard_or_gates(self):
        worktree = self.worktree()
        self.put(worktree, "docs/tasks/plan.md")
        with mock.patch.object(gate_on_stop, "same_file", side_effect=RuntimeError("bug")):
            message = self.guarded_stop(worktree)
        self.assertIn("Ignored-output check failed", message)

    def test_a_symbolic_link_is_compared_by_target_and_never_followed(self):
        worktree = self.worktree()
        (self.root / "secret").write_text("same\n")
        for base in (self.root, worktree):
            (base / "docs" / "tasks").mkdir(parents=True, exist_ok=True)
            os.symlink(self.root / "secret", base / "docs" / "tasks" / "link.md")
        self.assertEqual(self.stop(worktree), (0, ""))
        (worktree / "docs" / "tasks" / "link.md").unlink()
        os.symlink(worktree / "elsewhere", worktree / "docs" / "tasks" / "link.md")
        self.assertIn("docs/tasks/link.md", self.stop(worktree)[1])
        self.guarded_stop(worktree)

    def test_a_name_with_a_space_is_named_whole(self):
        worktree = self.worktree()
        self.put(worktree, "docs/tasks/my plan.md")
        self.assertIn("docs/tasks/my plan.md", self.stop(worktree)[1])


class RecordsTest(unittest.TestCase):
    """Each deny or ask, and each subagent start and stop, leaves one record (#584)."""

    def setUp(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        self.file = tmp / "records.jsonl"
        patcher = mock.patch.dict(os.environ, {session_records.ENV_FILE: str(self.file)})
        patcher.start()
        self.addCleanup(patcher.stop)

    def records(self):
        if not self.file.exists():
            return []
        return [json.loads(line) for line in self.file.read_text().splitlines()]

    def test_a_claude_deny_and_ask_are_recorded_with_the_agent(self):
        run_script("adapter_claude.py", claude_payload("docker compose down", agent_type="implementer"))
        run_script("adapter_claude.py", claude_payload("gh pr merge 3"))
        deny, ask = self.records()
        self.assertEqual((deny["record"], deny["action"], deny["agent_type"], deny["agent_id"],
                          deny["runtime"], deny["command"]),
                         ("decision", "deny", "implementer", "implementer-1", "claude",
                          "docker compose down"))
        self.assertTrue(deny["reason"])
        self.assertEqual((ask["action"], ask["agent_type"], ask["command"]),
                         ("ask", None, "gh pr merge 3"))

    def test_an_allowed_command_is_not_recorded(self):
        run_script("adapter_claude.py", claude_payload("git status"))
        self.assertEqual(self.records(), [])

    def test_a_record_that_cannot_be_written_changes_no_decision(self):
        self.file.mkdir()  # open() fails on a directory
        result = run_script("adapter_claude.py", claude_payload("docker compose down"),
                            in_process=False)
        self.assertEqual(result.returncode, 2)
        self.assertIn("Blocked by repository policy", result.stderr)
        result = run_script("adapter_claude.py", claude_payload("gh pr merge 3"))
        self.assertEqual(json.loads(result.stdout)["hookSpecificOutput"]["permissionDecision"], "ask")
        result = run_script("adapter_agy.py", agy_payload("docker compose down"))
        self.assertEqual(json.loads(result.stdout)["decision"], "deny")

    def bounded(self, name, stdin, cwd=REPO_ROOT, env=None):
        """Run an adapter as a real process that must answer within 5 s, from a copy of the
        policy directory without the project's file (#1350)."""
        try:
            return subprocess.run([sys.executable, str(policy_isolation.policy_copy() / name)],
                                  input=stdin, capture_output=True, text=True, cwd=cwd,
                                  env=env, timeout=5)
        except subprocess.TimeoutExpired:
            self.fail(f"{name} did not answer within 5 s")

    def test_a_fifo_at_the_records_path_keeps_each_decision(self):
        # A FIFO blocks a plain open() for writing until a reader comes; a hook past its
        # timeout does not block, so a hanging record would turn a deny into a pass-through.
        os.mkfifo(self.file)
        result = self.bounded("adapter_claude.py",
                              claude_payload("docker compose down", agent_type="implementer"))
        self.assertEqual(result.returncode, 2)
        self.assertIn("Blocked by repository policy", result.stderr)
        result = self.bounded("adapter_claude.py", claude_payload("gh pr merge 3"))
        self.assertEqual(json.loads(result.stdout)["hookSpecificOutput"]["permissionDecision"], "ask")
        result = self.bounded("adapter_agy.py", agy_payload("docker compose down"))
        self.assertEqual(json.loads(result.stdout)["decision"], "deny")

    def test_a_fifo_at_the_records_path_keeps_a_stop_blocked(self):
        os.mkfifo(self.file)
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root)
        subprocess.run(["git", "init", "-q", str(root)], check=True)
        (root / ".agents").mkdir()
        (root / ".agents" / "config.json").write_text(json.dumps({"test_command": "exit 3"}))
        result = self.bounded("gate_on_stop.py", json.dumps(
            {"cwd": str(root), "hook_event_name": "SubagentStop", "agent_id": "a1"}))
        self.assertEqual(result.returncode, 2)

    def test_a_record_error_of_any_kind_changes_no_decision(self):
        # The adapters guard the record call themselves, not only through the module contract.
        with mock.patch.object(session_records, "record_decision", side_effect=SystemExit(9)):
            result = run_script("adapter_claude.py", claude_payload("docker compose down"))
            self.assertEqual(result.returncode, 2)
            result = run_script("adapter_claude.py", claude_payload("gh pr merge 3"))
            self.assertEqual(result.returncode, 0)
            self.assertEqual(json.loads(result.stdout)["hookSpecificOutput"]["permissionDecision"],
                             "ask")
            result = run_script("adapter_agy.py", agy_payload("gh pr merge 3"))
            self.assertEqual(json.loads(result.stdout)["decision"], "force_ask")
        with mock.patch.object(session_records, "record_session", side_effect=SystemExit(9)):
            result = self.stop_hook({"hook_event_name": "SubagentStop", "agent_id": "a1"},
                                    {"test_command": "exit 3"})
            self.assertEqual(result.returncode, 2)

    def test_claude_records_into_the_project_directory(self):
        # CLAUDE_PROJECT_DIR names the session's project: a command run from another checkout
        # is recorded in the project's main checkout, not in the other one.
        project, other = Path(tempfile.mkdtemp()), Path(tempfile.mkdtemp())
        for path in (project, other):
            self.addCleanup(shutil.rmtree, path)
            subprocess.run(["git", "init", "-q", str(path)], check=True)
        env = {k: v for k, v in os.environ.items() if k != session_records.ENV_FILE}
        env["CLAUDE_PROJECT_DIR"] = str(project)
        result = self.bounded("adapter_claude.py",
                              claude_payload("docker compose down", cwd=other), env=env)
        self.assertEqual(result.returncode, 2)
        self.assertTrue((project / session_records.RECORDS_FILE).is_file())
        self.assertFalse((other / session_records.RECORDS_FILE).exists())

    def test_antigravity_records_into_the_workspace_root(self):
        # #605: the command's Cwd is the agent's choice; the record stays in the workspace's
        # main checkout and never creates state in another repository.
        project, other = Path(tempfile.mkdtemp()), Path(tempfile.mkdtemp())
        for path in (project, other):
            self.addCleanup(shutil.rmtree, path)
            subprocess.run(["git", "init", "-q", str(path)], check=True)
        env = {k: v for k, v in os.environ.items() if k != session_records.ENV_FILE}
        payload = json.dumps({"toolCall": {"name": "run_command", "args": {
            "CommandLine": "docker compose down", "Cwd": str(other)}},
            "stepIdx": 0, "workspacePaths": [str(project)]})
        result = self.bounded("adapter_agy.py", payload, cwd=project, env=env)
        self.assertEqual(json.loads(result.stdout)["decision"], "deny")
        self.assertTrue((project / session_records.RECORDS_FILE).is_file())
        self.assertFalse((other / ".agents").exists())

    def test_recording_off_in_the_config_writes_nothing(self):
        with mock.patch.object(policy, "load_config", return_value={"agent_records": False}):
            result = run_script("adapter_claude.py", claude_payload("docker compose down"))
        self.assertEqual(result.returncode, 2)
        self.assertEqual(self.records(), [])

    def test_an_antigravity_deny_and_ask_are_recorded(self):
        run_script("adapter_agy.py", agy_payload("docker compose down"))
        run_script("adapter_agy.py", agy_payload("gh pr merge 3"))
        run_script("adapter_agy.py", agy_payload("git status"))
        self.assertEqual([(r["action"], r["runtime"], r["command"]) for r in self.records()],
                         [("deny", "antigravity", "docker compose down"),
                          ("ask", "antigravity", "gh pr merge 3")])

    def stop_hook(self, payload, config=None):
        """Run the hook in a fresh checkout, whose untracked config makes the tree dirty."""
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root)
        subprocess.run(["git", "init", "-q", str(root)], check=True)
        (root / ".agents").mkdir()
        (root / ".agents" / "config.json").write_text(json.dumps(config or {}))
        return run_script("gate_on_stop.py", json.dumps({"cwd": str(root), **payload}))

    def test_a_subagent_start_is_recorded_and_runs_no_gate(self):
        result = self.stop_hook({"hook_event_name": "SubagentStart", "agent_id": "a1",
                                 "agent_type": "reviewer"}, {"test_command": "exit 3"})
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))
        [record] = self.records()
        self.assertEqual((record["record"], record["event"], record["agent_id"],
                          record["agent_type"], record["runtime"]),
                         ("session", "start", "a1", "reviewer", "claude"))

    def test_a_subagent_stop_records_its_outcome_and_transcript(self):
        stop = {"hook_event_name": "SubagentStop", "agent_id": "a1", "agent_type": "implementer",
                "agent_transcript_path": "/t/a1.jsonl"}
        self.assertEqual(self.stop_hook(stop).returncode, 0)
        [record] = self.records()
        self.assertEqual((record["event"], record["outcome"], record["blocked_by"],
                          record["transcript"], record["agent_type"]),
                         ("stop", "stopped", [], "/t/a1.jsonl", "implementer"))

    def usage_transcript(self, rows):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        path = tmp / "agent-a1.jsonl"
        path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
        return str(path)

    def test_a_subagent_stop_records_the_turns_and_tokens_of_its_transcript(self):
        # Ticket 103.1 AC3 (#965): Claude Code writes one row per content block, each with
        # its message's id and usage; the stop record counts each message once and skips
        # the API error row.
        def row(message_id, tokens, **extra):
            usage = dict(zip(("input_tokens", "output_tokens", "cache_creation_input_tokens",
                              "cache_read_input_tokens"), tokens))
            return dict({"type": "assistant", "message": {
                "id": message_id, "role": "assistant", "model": "claude-opus-5-5",
                "usage": usage}}, **extra)

        rows = [row("msg_1", (3, 40, 500, 6000))] * 3 + [row("msg_2", (1, 10, 0, 7000))] * 2
        rows.append(row("msg_3", (9, 9, 9, 9), isApiErrorMessage=True))
        stop = {"hook_event_name": "SubagentStop", "agent_id": "a1", "agent_type": "implementer",
                "agent_transcript_path": self.usage_transcript(rows)}
        self.assertEqual(self.stop_hook(stop).returncode, 0)
        [record] = self.records()
        self.assertEqual((record["turns"], record["input_tokens"], record["output_tokens"],
                          record["cache_creation_input_tokens"],
                          record["cache_read_input_tokens"]), (2, 4, 50, 500, 13000))

    def test_a_subagent_stop_without_usage_is_recorded_without_those_fields(self):
        # Another runtime's transcript holds no usage: the same answer, and no token field.
        grok = {"hookEventName": "subagent_stop", "hook_event_name": "SubagentStop",
                "subagentType": "reviewer",
                "subagentId": "g1", "sessionId": "g1",
                "transcriptPath": self.usage_transcript([{"role": "assistant",
                                                          "content": "done"}])}
        claude = {"hook_event_name": "SubagentStop", "agent_id": "a1",
                  "agent_type": "implementer", "agent_transcript_path": "/t/missing.jsonl"}
        for payload in (grok, claude):
            result = self.stop_hook(payload)
            self.assertEqual((result.returncode, result.stdout), (0, ""))
        for record in self.records():
            self.assertEqual((record["event"], record["outcome"]), ("stop", "stopped"))
            for name in ("turns", "input_tokens", "output_tokens",
                         "cache_creation_input_tokens", "cache_read_input_tokens"):
                self.assertNotIn(name, record)
        self.assertEqual([record["runtime"] for record in self.records()], ["grok", "claude"])

    def test_a_blocked_subagent_stop_names_what_blocked_it(self):
        result = self.stop_hook({"hook_event_name": "SubagentStop", "agent_id": "a1"},
                                {"test_command": "exit 3"})
        self.assertEqual(result.returncode, 2)
        [record] = self.records()
        self.assertEqual((record["outcome"], record["blocked_by"]), ("blocked", ["gate"]))

    def test_the_stop_outcome_names_each_check_that_blocked(self):
        self.assertEqual(gate_on_stop.blocked_by(0, "Stop gate: x"), [])
        self.assertEqual(gate_on_stop.blocked_by(2, "Process guard: 1\n\nStop gate: x"),
                         ["guard", "gate"])
        self.assertEqual(gate_on_stop.blocked_by(2, "Ignored output: 1 file\n\nStop gate: x"),
                         ["ignored-output", "gate"])
        self.assertEqual(gate_on_stop.blocked_by(2, "Ignored-output check failed (e)"),
                         ["ignored-output"])

    def test_gate_output_naming_a_check_does_not_add_it(self):
        # #605: only the hook's own reason lines count, not text the gate's output carries.
        output = "Stop gate: `test_command` exited 1.\nFAIL: Process guard: 1 process(es)"
        self.assertEqual(gate_on_stop.blocked_by(2, output), ["gate"])
        self.assertEqual(gate_on_stop.blocked_by(2, output + "\n\nProcess guard: 2\n\nIgnored "
                                                 "output: 1"), ["gate"])
        self.assertEqual(gate_on_stop.blocked_by(2, "Ignored output: 1 file\n  Process guard:"),
                         ["ignored-output"])

    def linked_worktree(self):
        """A main checkout with one commit and a linked worktree on a branch: (main, worktree)."""
        main = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, main)
        env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.com",
                   GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.com")
        for args in (["init", "-q"], ["commit", "-q", "--allow-empty", "-m", "base"],
                     ["worktree", "add", "-q", "-b", "fix-1.1-nits", str(main / "wt")]):
            subprocess.run(["git", *args], cwd=main, env=env, check=True)
        return main, main / "wt"

    def test_a_subagent_stop_records_its_worktree_and_head(self):
        # #747 item 5: the janitor ties a branch to a stopped agent by these two fields.
        _, worktree = self.linked_worktree()
        head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=worktree, capture_output=True,
                              text=True, check=True).stdout.strip()
        result = run_script("gate_on_stop.py", json.dumps(
            {"cwd": str(worktree), "hook_event_name": "SubagentStop", "agent_id": "a1"}))
        self.assertEqual(result.returncode, 0, result.stderr)
        [record] = self.records()
        self.assertEqual((record["worktree"], record["head"], record["branch"]),
                         (str(worktree), head, "fix-1.1-nits"))

    def test_the_stop_hook_removes_unlocks_and_deletes_nothing(self):
        # #747 item 5: hooks record and gate; removal stays with scripts/agents_clean.py.
        main, worktree = self.linked_worktree()
        subprocess.run(["git", "worktree", "lock", str(worktree)], cwd=main, check=True)
        log, bin_dir = main / "git.log", main / "bin"
        bin_dir.mkdir()
        (bin_dir / "git").write_text(f'#!/bin/sh\nprintf "%s\\n" "$*" >> "{log}"\n'
                                     f'exec "{shutil.which("git")}" "$@"\n')
        (bin_dir / "git").chmod(0o755)
        env = dict(os.environ, PATH=f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
        result = run_script("gate_on_stop.py", json.dumps(
            {"cwd": str(worktree), "hook_event_name": "SubagentStop", "agent_id": "a1"}),
            env=env, in_process=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = log.read_text().splitlines()
        self.assertTrue(calls, "the hook ran no git command through the logging wrapper")
        for call in calls:
            words = call.split()
            for forbidden in (("worktree", "remove"), ("worktree", "unlock"),
                              ("worktree", "prune"), ("branch", "-d"), ("branch", "-D"),
                              ("update-ref",)):
                self.assertFalse(all(word in words for word in forbidden), call)
        listing = subprocess.run(["git", "worktree", "list", "--porcelain"], cwd=main,
                                 capture_output=True, text=True, check=True).stdout
        self.assertIn(f"worktree {worktree}\n", listing)
        self.assertIn("\nlocked", listing)

    def test_the_main_session_stop_is_not_recorded(self):
        self.assertEqual(self.stop_hook({"hook_event_name": "Stop"}).returncode, 0)
        self.assertEqual(self.records(), [])

    def test_the_settings_run_the_hook_on_subagent_start(self):
        settings = json.loads((REPO_ROOT / ".claude" / "settings.json").read_text())
        commands = [h["command"] for e in settings["hooks"]["SubagentStart"] for h in e["hooks"]]
        self.assertEqual(commands, ['python3 "$CLAUDE_PROJECT_DIR/.agents/policy/gate_on_stop.py"'])


# What scripts/agent_launch.py changes in a launched role's environment: the three role
# variables, the agent identity (GH_CONFIG_DIR and the git author and committer, #1088) without
# the caller's GitHub tokens, no BASH_ENV or ENV, and the runtime's GIT_EDITOR=false (#1089).
LAUNCHED_SET = {
    "AGENT_ROLE": "reviewer", "AGENT_LAUNCH_ID": "0123456789abcdef",
    "AGENTS_HOOK_ROOT": str(REPO_ROOT), "GIT_EDITOR": "false",
    "GIT_AUTHOR_NAME": "Launched", "GIT_AUTHOR_EMAIL": "launched@example.com",
    "GIT_COMMITTER_NAME": "Launched", "GIT_COMMITTER_EMAIL": "launched@example.com",
}
LAUNCHED_REMOVED = ("GH_TOKEN", "GITHUB_TOKEN", "GH_ENTERPRISE_TOKEN",
                    "GITHUB_ENTERPRISE_TOKEN", "BASH_ENV", "ENV")
# Set in the child run below, so that run does not start another.
LAUNCHED_RUN = "POLICY_TESTS_LAUNCHED_RUN"


@unittest.skipIf(os.environ.get(LAUNCHED_RUN), "the launched-environment run itself")
class LaunchedEnvironmentTest(unittest.TestCase):
    """This module passes inside a role the launcher started as it does outside (#1094)."""

    def test_the_module_passes_in_a_launched_roles_environment(self):
        with tempfile.TemporaryDirectory() as gh_config:
            env = {k: v for k, v in os.environ.items() if k not in LAUNCHED_REMOVED}
            env.update(LAUNCHED_SET, GH_CONFIG_DIR=gh_config, **{LAUNCHED_RUN: "1"})
            result = subprocess.run(
                [sys.executable, "-m", "unittest", Path(__file__).stem],
                cwd=Path(__file__).parent, env=env, capture_output=True, text=True,
                timeout=170)
        self.assertEqual(result.returncode, 0, result.stderr[-4000:])


if __name__ == "__main__":
    unittest.main()
