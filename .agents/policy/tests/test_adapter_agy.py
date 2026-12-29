"""Contract tests for the Antigravity adapter, adapter_agy.py, and launch-bound reviewer verdicts.

Run: python3 -m unittest discover -s .agents/policy/tests -p 'test_adapter_agy.py' -v
"""
import contextlib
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

import policy  # noqa: E402
import policy_isolation  # noqa: E402
import session_records  # noqa: E402
from script_harness import run_script as run_in_process  # noqa: E402


def agy_payload(command, workspace=REPO_ROOT, cwd=None):
    return json.dumps({
        "toolCall": {"name": "run_command",
                     "args": {"CommandLine": command, "Cwd": str(cwd or workspace)}},
        "stepIdx": 0,
        "workspacePaths": [str(workspace)],
    })


def run_adapter(stdin, cwd=REPO_ROOT, env=None, in_process=True, timeout=30):
    """Run the adapter: in process, or as a real process from a copy of the policy directory
    without the project's file (#1350)."""
    if in_process:
        return run_in_process(POLICY_DIR / "adapter_agy.py", input=stdin, cwd=cwd, env=env)
    script = policy_isolation.policy_copy() / "adapter_agy.py"
    return subprocess.run([sys.executable, str(script)], input=stdin, capture_output=True,
                          text=True, cwd=cwd, env=env, timeout=timeout)


def setUpModule():
    # The adapter run in process judges the template's rules, never a project's file (#1314).
    policy_isolation.isolate_project_policy()
    records = tempfile.TemporaryDirectory()
    patcher = mock.patch.dict(os.environ, {session_records.ENV_FILE:
                                           str(Path(records.name) / "records.jsonl")},
                              clear=False)
    patcher.start()
    unittest.addModuleCleanup(records.cleanup)
    unittest.addModuleCleanup(patcher.stop)
    for name in ("AGENT_ROLE", "AGENT_LAUNCH_ID", "AGENTS_HOOK_ROOT"):
        os.environ.pop(name, None)


class AgyAdapterBindingTest(unittest.TestCase):
    """Launched roles bind through the launch record and a live launcher ancestor (#829)."""

    VERDICT_BODY = "REVIEW-VERDICT: APPROVE\nREVIEWED-HEAD: abc1234def56\n"
    VERDICT_CMD = "gh pr comment 3 --body-file verdict.md"

    def checkout(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        subprocess.run(["git", "init", "-q", str(tmp)], check=True)
        return tmp

    def write_launch(self, checkout, launch_id="ab" * 8, role="reviewer", launcher_pid=None):
        common = checkout / ".git"
        path = common / policy.LAUNCH_RECORD
        path.parent.mkdir(parents=True, exist_ok=True)
        launcher_pid = launcher_pid if launcher_pid is not None else os.getpid()
        record = {"id": launch_id, "role": role, "pr": 3, "base": "dev",
                  "head_at_start": "abc1234", "worktree": str(checkout),
                  "launcher_pid": launcher_pid, "time": "2026-11-20T00:00:00Z"}
        path.write_text(json.dumps(record) + "\n", encoding="utf-8")

    def run_bound(self, command, checkout, launch_id="ab" * 8, role="reviewer",
                  alive=True, ancestor=True, hook_root=None, extra_env=None):
        import role_binding
        env = {k: v for k, v in os.environ.items()
               if k not in ("AGENT_ROLE", "AGENT_LAUNCH_ID", "AGENTS_HOOK_ROOT")}
        env.update(AGENT_ROLE=role, AGENT_LAUNCH_ID=launch_id,
                   AGENTS_HOOK_ROOT=str(hook_root or REPO_ROOT))
        if extra_env:
            env.update(extra_env)
        patches = [mock.patch.object(role_binding, "_pid_alive", return_value=alive),
                   mock.patch.object(role_binding, "ancestors",
                                     return_value={os.getpid(), 42} if ancestor else {os.getpid()})]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        return run_adapter(agy_payload(command, workspace=checkout, cwd=checkout), env=env)

    def decision(self, result):
        return json.loads(result.stdout)["decision"]

    def test_a_bound_reviewer_posts_and_records_a_verdict(self):
        checkout = self.checkout()
        (checkout / "verdict.md").write_text(self.VERDICT_BODY)
        self.write_launch(checkout)
        result = self.run_bound(self.VERDICT_CMD, checkout)
        self.assertEqual(self.decision(result), "ask")
        record = checkout / ".git" / policy.VERDICT_RECORD
        [entry] = [json.loads(line) for line in record.read_text().splitlines()]
        self.assertEqual((entry["verdict"], entry["head"], entry["runtime"], entry["agent_id"]),
                         ("APPROVE", "abc1234def56", "antigravity", "ab" * 8))

    def test_a_prompt_prefix_does_not_bind(self):
        checkout = self.checkout()
        (checkout / "objective.md").write_text(
            "Objective: review pr\n" + self.VERDICT_BODY, encoding="utf-8")
        result = run_adapter(agy_payload("gh pr comment 3 --body-file objective.md",
                                         workspace=checkout, cwd=checkout))
        self.assertEqual(self.decision(result), "deny")
        self.assertFalse((checkout / ".git" / policy.VERDICT_RECORD).exists())

    def test_a_tmp_marker_does_not_bind(self):
        checkout = self.checkout()
        (checkout / "verdict.md").write_text(self.VERDICT_BODY)
        marker = Path("/tmp/agy-role-marker-829")
        marker.write_text("reviewer\n", encoding="utf-8")
        self.addCleanup(marker.unlink, missing_ok=True)
        env = {"AGY_ROLE_MARKER_FILE": str(marker)}
        result = self.run_bound(self.VERDICT_CMD, checkout, extra_env=env)
        self.assertEqual(self.decision(result), "deny")
        self.assertFalse((checkout / ".git" / policy.VERDICT_RECORD).exists())

    def test_a_variable_without_a_record_denies_and_records_nothing(self):
        checkout = self.checkout()
        (checkout / "verdict.md").write_text(self.VERDICT_BODY)
        env = {k: v for k, v in os.environ.items()
               if k not in ("AGENT_ROLE", "AGENT_LAUNCH_ID", "AGENTS_HOOK_ROOT")}
        env.update(AGENT_ROLE="reviewer", AGENT_LAUNCH_ID="ab" * 8,
                   AGENTS_HOOK_ROOT=str(REPO_ROOT))
        result = run_adapter(agy_payload(self.VERDICT_CMD, workspace=checkout, cwd=checkout), env=env)
        self.assertEqual(self.decision(result), "deny")
        self.assertFalse((checkout / ".git" / policy.VERDICT_RECORD).exists())

    def test_a_record_for_another_role_denies(self):
        checkout = self.checkout()
        (checkout / "verdict.md").write_text(self.VERDICT_BODY)
        self.write_launch(checkout, role="implementer")
        result = self.run_bound(self.VERDICT_CMD, checkout)
        self.assertEqual(self.decision(result), "deny")

    def test_a_dead_launcher_pid_denies(self):
        checkout = self.checkout()
        (checkout / "verdict.md").write_text(self.VERDICT_BODY)
        self.write_launch(checkout, launcher_pid=999999)
        result = self.run_bound(self.VERDICT_CMD, checkout, alive=False)
        self.assertEqual(self.decision(result), "deny")

    def test_a_non_ancestor_launcher_pid_denies(self):
        checkout = self.checkout()
        (checkout / "verdict.md").write_text(self.VERDICT_BODY)
        self.write_launch(checkout, launcher_pid=42)
        result = self.run_bound(self.VERDICT_CMD, checkout, ancestor=False)
        self.assertEqual(self.decision(result), "deny")

    def test_unbound_verdict_posts_are_denied_with_unblock_paths(self):
        result = run_adapter(agy_payload(
            'gh pr comment 3 --body "REVIEW-VERDICT: APPROVE\\nREVIEWED-HEAD: abc1234def56"'))
        answer = json.loads(result.stdout)
        self.assertEqual(answer["decision"], "deny")
        self.assertIn("agent_launch.py", answer.get("reason", ""))


class AgyReviewScriptTest(unittest.TestCase):
    """#1600 AC1, #1205: the adapter passes the policy the `is_script` predicate the Claude
    adapter builds (adapter_claude.script_predicate, template ADR 0021), so a bound Reviewer
    runs a `review_commands` entry naming a repository script as under Claude Code; without
    that predicate the entry is judged as before (denied)."""

    SCRIPTS = ("python3 scripts/rule_repeats.py",
               "python3 scripts/pr_checks.py --local feat/sprint-1-x")
    LAUNCH_ID = "cd" * 8

    def setUp(self):
        config = dict(policy.load_config())
        config.update(read_only_agents=["reviewer"],
                      review_commands=["python3 scripts/rule_repeats.py",
                                       "python3 scripts/pr_checks.py --local *"])
        self.config = config
        import role_binding
        for patch in (mock.patch.object(policy, "load_config", return_value=config),
                      mock.patch.object(role_binding, "_pid_alive", return_value=True),
                      mock.patch.object(role_binding, "ancestors",
                                        return_value={os.getpid(), 42})):
            patch.start()
            self.addCleanup(patch.stop)

    def checkout(self):
        """A checkout with both scripts and a launch record binding a Reviewer."""
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        subprocess.run(["git", "init", "-q", str(tmp)], check=True)
        (tmp / "scripts").mkdir()
        for name in ("rule_repeats.py", "pr_checks.py"):
            (tmp / "scripts" / name).write_text("print('ok')\n", encoding="utf-8")
        record = {"id": self.LAUNCH_ID, "role": "reviewer", "pr": 3, "base": "dev",
                  "head_at_start": "abc1234", "worktree": str(tmp), "launcher_pid": 42,
                  "time": "2026-12-24T00:00:00Z"}
        path = tmp / ".git" / policy.LAUNCH_RECORD
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(record) + "\n", encoding="utf-8")
        return tmp

    def judged(self, command, checkout):
        """The adapter's answer and the `is_script` it passed the policy."""
        env = {k: v for k, v in os.environ.items()
               if k not in ("AGENT_ROLE", "AGENT_LAUNCH_ID", "AGENTS_HOOK_ROOT")}
        env.update(AGENT_ROLE="reviewer", AGENT_LAUNCH_ID=self.LAUNCH_ID,
                   AGENTS_HOOK_ROOT=str(REPO_ROOT))
        with mock.patch.object(policy, "evaluate_in_time",
                               wraps=policy.evaluate_in_time) as evaluate:
            result = run_adapter(agy_payload(command, workspace=checkout, cwd=checkout),
                                 env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout), evaluate.call_args.kwargs

    def test_a_bound_reviewer_runs_a_review_commands_script(self):
        checkout = self.checkout()
        for command in self.SCRIPTS:
            with self.subTest(command=command):
                answer, kwargs = self.judged(command, checkout)
                self.assertEqual(kwargs.get("agent"), "reviewer")
                self.assertEqual(answer["decision"], "ask", answer)

    def test_the_adapter_passes_the_claude_adapters_is_script(self):
        import adapter_claude
        checkout = self.checkout()
        _, kwargs = self.judged(self.SCRIPTS[0], checkout)
        is_script = kwargs.get("is_script")
        self.assertIsNotNone(is_script)
        self.assertTrue(is_script("scripts/rule_repeats.py"))
        (checkout / "scripts" / "linked.py").symlink_to(checkout / "scripts" / "pr_checks.py")
        self.assertFalse(is_script("scripts/linked.py"))
        claude = adapter_claude.script_predicate(str(checkout))
        for path in ("scripts/rule_repeats.py", "scripts/linked.py", "scripts/missing.py"):
            self.assertEqual(is_script(path), claude(path), path)

    def test_without_the_script_predicate_a_review_script_is_denied_as_before(self):
        checkout = self.checkout()
        with mock.patch.dict(sys.modules, {"adapter_claude": None}):
            answer, kwargs = self.judged(self.SCRIPTS[0], checkout)
        self.assertIsNone(kwargs.get("is_script"))
        self.assertEqual(answer["decision"], "deny", answer)
        self.assertEqual(answer["decision"], {
            "allow": "ask", "ask": "force_ask", "deny": "deny"}[policy.evaluate(
                self.SCRIPTS[0], self.config, agent="reviewer").action])


class AgyBodyFileTest(unittest.TestCase):
    """#1600 AC2: a `--body-file` is read against the command's own working directory, so a
    session in a sibling worktree of the workspace (`../skills-integrate-91`) posts its draft,
    while a file outside the workspace and outside that checkout is still not read."""

    BODY = "## Context & Motivation\n- **Goal / Problem**: a plain body.\n"

    def setUp(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        self.workspace = tmp / "skills"
        self.sibling = tmp / "skills-integrate-91"
        self.outside = tmp / "outside"
        subprocess.run(["git", "init", "-q", str(self.workspace)], check=True)
        drafts = self.sibling / "docs" / "drafts" / "prs"
        drafts.mkdir(parents=True)
        self.outside.mkdir()
        # A linked worktree holds a one-line `gitdir:` file, not a directory.
        (self.sibling / ".git").write_text(
            f"gitdir: {self.workspace / '.git' / 'worktrees' / 'integrate'}\n", encoding="utf-8")
        (drafts / "pr_sprint.md").write_text(self.BODY, encoding="utf-8")
        (self.outside / "body.md").write_text(self.BODY, encoding="utf-8")
        (self.sibling / "link.md").symlink_to(self.outside / "body.md")

    def answer(self, path, cwd):
        result = run_adapter(agy_payload(f"gh pr comment 3 --body-file {path}",
                                         workspace=self.workspace, cwd=cwd))
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_a_sibling_worktree_reads_its_draft_from_its_own_directory(self):
        cases = ((self.sibling, "docs/drafts/prs/pr_sprint.md"),
                 (self.sibling / "docs", "drafts/prs/pr_sprint.md"),
                 (self.sibling, str(self.sibling / "docs" / "drafts" / "prs" / "pr_sprint.md")))
        for cwd, path in cases:
            with self.subTest(cwd=str(cwd), path=path):
                answer = self.answer(path, cwd)
                self.assertEqual(answer["decision"], "ask", answer)

    def test_a_verdict_in_the_sibling_draft_is_still_judged(self):
        verdict = self.sibling / "docs" / "drafts" / "prs" / "verdict.md"
        verdict.write_text("REVIEW-VERDICT: APPROVE\nREVIEWED-HEAD: abc1234def56\n")
        answer = self.answer("docs/drafts/prs/verdict.md", self.sibling)
        self.assertEqual(answer["decision"], "deny")
        self.assertIn("REVIEW-VERDICT", answer["reason"])
        self.assertNotIn("cannot be read", answer["reason"])

    def test_a_file_outside_the_workspace_and_the_checkout_is_not_read(self):
        for cwd, path in ((self.sibling, "../outside/body.md"), (self.sibling, "link.md"),
                          (self.outside, "body.md")):
            with self.subTest(cwd=str(cwd), path=path):
                answer = self.answer(path, cwd)
                self.assertEqual(answer["decision"], "deny", answer)
                self.assertIn("cannot be read", answer["reason"])

    def test_a_symlink_loop_is_a_file_that_cannot_be_read(self):
        # Before Python 3.13, Path.resolve() raises RuntimeError on a loop: the reader
        # answers None, so the policy says "cannot be read", not a hook error.
        (self.sibling / "loop-a.md").symlink_to(self.sibling / "loop-b.md")
        (self.sibling / "loop-b.md").symlink_to(self.sibling / "loop-a.md")
        answer = self.answer("loop-a.md", self.sibling)
        self.assertEqual(answer["decision"], "deny", answer)
        self.assertIn("cannot be read", answer["reason"])


def file_payload(tool, args, workspace):
    """A `PreToolUse` call of a file tool, in the envelope of the one captured payload
    (fixtures/agy/payloads.json, `preToolUse_run_command_main`): `toolCall.name`,
    `toolCall.args`, `cwd`, and `workspacePaths`. No captured payload shows a file tool's
    `args`, so these tests name the file under a scratch key, never a guessed one."""
    return json.dumps({
        "cwd": str(workspace), "hookEventName": "PreToolUse", "stepIdx": 2,
        "toolCall": {"args": args, "id": "call_1", "name": tool},
        "workspacePaths": [str(workspace)],
    })


class AgyFileToolTest(unittest.TestCase):
    """#1178: the adapter decides a file-writing tool call with policy.evaluate_file_write
    (template ADR 0068), and denies one whose path it cannot read: no `toolCall.args` key is
    recorded for these tools, so every such call is denied until one is."""

    FILE_TOOLS = ("write_to_file", "replace_file_content")
    SCRATCH_KEY = "ScratchPathKey"
    checkout = AgyAdapterBindingTest.checkout

    def judged(self, stdin, role=None, keys=None):
        """The adapter's answer with `keys` as the recorded path keys and `role` bound."""
        import adapter_agy
        out = io.StringIO()
        keys = (self.SCRATCH_KEY,) if keys is None else keys
        with mock.patch.object(adapter_agy, "FILE_PATH_KEYS", keys), \
                mock.patch.object(adapter_agy.role_binding, "bound_role", return_value=role), \
                mock.patch.object(sys, "stdin", io.StringIO(stdin)), \
                contextlib.redirect_stdout(out):
            self.assertEqual(adapter_agy.main(), 0)
        return json.loads(out.getvalue())

    def test_the_adapter_names_the_file_tools_and_records_no_path_key(self):
        import adapter_agy
        self.assertEqual(tuple(adapter_agy.FILE_TOOLS), self.FILE_TOOLS)
        self.assertEqual(tuple(adapter_agy.FILE_PATH_KEYS), ())

    def test_a_file_tool_call_is_denied_while_no_path_key_is_recorded(self):
        checkout = self.checkout()
        for tool in self.FILE_TOOLS:
            for args in ({self.SCRATCH_KEY: "notes.md"}, {}, None, "notes.md"):
                with self.subTest(tool=tool, args=args):
                    result = run_adapter(file_payload(tool, args, checkout))
                    self.assertEqual(result.returncode, 0, result.stderr)
                    answer = json.loads(result.stdout)
                    self.assertEqual(answer["decision"], "deny")
                    self.assertIn("failing closed", answer["reason"])

    def test_a_real_process_denies_a_file_tool_call(self):
        result = run_adapter(file_payload("write_to_file", {self.SCRATCH_KEY: "notes.md"},
                                          self.checkout()), in_process=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["decision"], "deny")

    def test_a_readable_path_is_decided_by_the_file_write_judge(self):
        checkout = self.checkout()
        for tool in self.FILE_TOOLS:
            with self.subTest(tool=tool), \
                    mock.patch.object(policy, "evaluate_file_write",
                                      wraps=policy.evaluate_file_write) as judge:
                answer = self.judged(file_payload(tool, {self.SCRATCH_KEY: "notes.md"}, checkout))
                self.assertEqual(answer, {"decision": "ask"})
                self.assertEqual({call.args[1] for call in judge.call_args_list},
                                 {"notes.md", os.path.realpath(checkout / "notes.md")})

    def test_the_main_session_always_gets_the_prompt_before_a_protected_write(self):
        checkout = self.checkout()
        for path in (".agents/hooks.json", ".git/config", ".claude/settings.json"):
            with self.subTest(path=path):
                answer = self.judged(file_payload("replace_file_content",
                                                  {self.SCRATCH_KEY: path}, checkout))
                self.assertEqual(answer["decision"], "force_ask")
                self.assertIn("template ADR 0068", answer["reason"])

    def test_a_bound_role_is_denied_a_protected_write_and_a_read_only_role_every_write(self):
        checkout = self.checkout()
        protected = file_payload("write_to_file", {self.SCRATCH_KEY: ".agents/hooks.json"},
                                 checkout)
        ordinary = file_payload("write_to_file", {self.SCRATCH_KEY: "notes.md"}, checkout)
        answer = self.judged(protected, role="implementer")
        self.assertEqual(answer["decision"], "deny")
        self.assertIn("template ADR 0068", answer["reason"])
        self.assertEqual(self.judged(ordinary, role="implementer"), {"decision": "ask"})
        self.assertEqual(self.judged(ordinary, role="reviewer")["decision"], "deny")

    def test_the_path_a_symlink_resolves_to_is_judged_and_the_stricter_kept(self):
        checkout = self.checkout()
        (checkout / ".agents").mkdir()
        (checkout / ".agents" / "hooks.json").write_text("{}\n")
        (checkout / "notes.md").symlink_to(checkout / ".agents" / "hooks.json")
        stdin = file_payload("write_to_file", {self.SCRATCH_KEY: "notes.md"}, checkout)
        self.assertEqual(self.judged(stdin)["decision"], "force_ask")
        self.assertEqual(self.judged(stdin, role="implementer")["decision"], "deny")

    def test_a_path_that_is_no_text_or_a_broken_judge_is_denied(self):
        checkout = self.checkout()
        for value in (7, "", None, ["notes.md"]):
            with self.subTest(value=value):
                answer = self.judged(file_payload("write_to_file", {self.SCRATCH_KEY: value},
                                                  checkout))
                self.assertEqual(answer["decision"], "deny")
        stdin = file_payload("write_to_file", {self.SCRATCH_KEY: "notes.md"}, checkout)
        for outcome in (RuntimeError("broken"), SystemExit(0), policy.Decision("maybe", "")):
            with self.subTest(outcome=outcome), \
                    mock.patch.object(policy, "evaluate_file_write", side_effect=[outcome] * 2):
                self.assertEqual(self.judged(stdin)["decision"], "deny")

    def test_a_tool_that_writes_no_file_stays_neutral(self):
        answer = self.judged(file_payload("view_file", {self.SCRATCH_KEY: ".git/config"},
                                          self.checkout()))
        self.assertEqual(answer, {"decision": "ask"})


class AgyHooksMigrationTest(unittest.TestCase):
    """The installer migration rewrites only the template's own hook entries (#829)."""

    def test_the_migration_is_idempotent(self):
        import role_binding
        project = {"command-policy": {"enabled": True, "PreToolUse": [{
            "matcher": "run_command",
            "hooks": [{"type": "command",
                       "command": role_binding._AGY_TEMPLATE_SHELL, "timeout": 10}]}]}}
        template = json.loads((REPO_ROOT / ".agents" / "hooks.json").read_text())
        first, changed = role_binding.migrate_agy_hooks(json.loads(json.dumps(project)), template)
        self.assertTrue(changed)
        command = first["command-policy"]["PreToolUse"][0]["hooks"][0]["command"]
        self.assertEqual(command, role_binding._AGY_ANCHORED_SHELL)
        second, changed = role_binding.migrate_agy_hooks(json.loads(json.dumps(first)), template)
        self.assertFalse(changed)
        self.assertEqual(second, first)

    @unittest.skipUnless((REPO_ROOT / "scripts" / "install_migrations.json").exists(),
                         "install_migrations.json is not installed into projects")
    def test_the_migrations_table_names_the_hooks_release(self):
        table = json.loads((REPO_ROOT / "scripts" / "install_migrations.json").read_text())
        self.assertEqual(table["agy_hooks"]["path"], ".agents/hooks.json")


if __name__ == "__main__":
    unittest.main()