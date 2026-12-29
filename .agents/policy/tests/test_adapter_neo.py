"""Contract tests for the Neo adapter, adapter_neo.py, and its project hook file.

Neo's PreToolUse contract (Neo's docs/guide/hooks.md, "Deciding a tool call"): one JSON object
on stdin with `tool_name`, `tool_input` (`command`, optional `cwd` relative to the workspace)
and `cwd` (the workspace, or null); the answer is `{"decision": "deny"|"ask", "reason": ...}` on
stdout, no output with exit 0 is no opinion, and a non-zero exit, a timeout, or bad output denies.

Run: python3 -m unittest discover -s .agents/policy/tests -v
"""
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import tomllib
import unittest
from pathlib import Path
from unittest import mock

POLICY_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = POLICY_DIR.parents[1]
sys.path.insert(0, str(POLICY_DIR))

import policy  # noqa: E402
import policy_isolation  # noqa: E402
import runtime_table  # noqa: E402
import session_records  # noqa: E402
from script_harness import run_script as run_in_process  # noqa: E402


def setUpModule():
    # The adapter run in process judges the template's rules, never a project's file (#1314).
    policy_isolation.isolate_project_policy()
    # Each deny or ask is appended to the agent records (#584); these tests write a scratch file.
    records = tempfile.TemporaryDirectory()
    patcher = mock.patch.dict(os.environ, {session_records.ENV_FILE:
                                           str(Path(records.name) / "records.jsonl")})
    patcher.start()
    unittest.addModuleCleanup(records.cleanup)
    unittest.addModuleCleanup(patcher.stop)


def neo_payload(command, tool="run_command", tool_cwd=None, workspace=REPO_ROOT):
    """The payload Neo sends to a `pre_tool_use` hook."""
    tool_input = {"command": command}
    if tool_cwd is not None:
        tool_input["cwd"] = tool_cwd
    return json.dumps({
        "event": "PreToolUse",
        "hookEventName": "PreToolUse",
        "session_id": "session-0",
        "submission_id": "s1",
        "call_id": "c1",
        "cwd": None if workspace is None else str(workspace),
        "tool_name": tool,
        "tool_input": tool_input,
    })


def run_adapter(stdin, cwd=REPO_ROOT, env=None, in_process=True, timeout=30):
    """Run the adapter: in process, or as a real process from a copy of the policy directory
    without the project's file (#1350)."""
    if in_process:
        return run_in_process(POLICY_DIR / "adapter_neo.py", input=stdin, cwd=cwd, env=env)
    script = policy_isolation.policy_copy() / "adapter_neo.py"
    return subprocess.run([sys.executable, str(script)], input=stdin, capture_output=True,
                          text=True, cwd=cwd, env=env, timeout=timeout)


class NeoAdapterTest(unittest.TestCase):
    def decision(self, command, **kwargs):
        result = run_adapter(neo_payload(command, **kwargs))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return json.loads(result.stdout) if result.stdout.strip() else None

    def test_deny_is_a_json_decision_with_the_reason(self):
        answer = self.decision("docker compose down")
        self.assertEqual(set(answer), {"decision", "reason"})
        self.assertEqual(answer["decision"], "deny")
        self.assertIn("Blocked by repository policy", answer["reason"])
        self.assertIn("docker compose", answer["reason"])
        self.assertEqual(self.decision("git merge feature")["decision"], "deny")

    def test_ask_is_a_json_decision_with_the_reason(self):
        answer = self.decision("gh pr merge 3")
        self.assertEqual(answer["decision"], "ask")
        self.assertTrue(answer["reason"])

    def test_allow_says_nothing_and_never_grants_permission(self):
        for command in ("git status", "echo hello"):
            with self.subTest(command=command):
                result = run_adapter(neo_payload(command))
                self.assertEqual((result.returncode, result.stdout), (0, ""))

    def test_a_real_process_answers_by_the_contract(self):
        result = run_adapter(neo_payload("docker compose down"), in_process=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["decision"], "deny")
        result = run_adapter(neo_payload("git status"), in_process=False)
        self.assertEqual((result.returncode, result.stdout), (0, ""))

    def test_global_options_and_keywords_do_not_hide_a_gate(self):
        self.assertEqual(self.decision("git -C . merge feature")["decision"], "deny")
        self.assertEqual(self.decision("if true; then gh pr merge 3; fi")["decision"], "ask")

    def test_staging_a_directory_is_denied_from_the_workspace(self):
        self.assertEqual(self.decision("git add .agents")["decision"], "deny")
        self.assertIsNone(self.decision("git add README.md"))

    def test_the_commands_own_cwd_is_relative_to_the_workspace(self):
        # `policy` is a directory under .agents, not at the root: the call's own `cwd` decides.
        self.assertFalse((REPO_ROOT / "policy").exists())
        answer = self.decision("git add policy", tool_cwd=".agents")
        self.assertEqual(answer["decision"], "deny")
        self.assertIn("Directory-level staging", answer["reason"])
        self.assertIsNone(self.decision("git add policy"))

    def test_a_payload_without_a_workspace_is_still_judged(self):
        self.assertEqual(self.decision("docker compose down", workspace=None)["decision"], "deny")

    def test_every_call_is_judged_as_the_main_session(self):
        # Neo's payload names no agent: a verdict line is denied as for the main session.
        answer = self.decision('gh pr comment 3 --body "REVIEW-VERDICT: APPROVE"')
        self.assertEqual(answer["decision"], "deny")

    def test_a_verdict_line_in_a_body_file_is_judged_as_under_claude_code(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            (workspace / "verdict.md").write_text("ok\n\nREVIEW-VERDICT: APPROVE\n")
            (workspace / "plain.md").write_text("a note\n")
            for command in ("gh pr comment 3 --body-file verdict.md",
                            f"gh pr comment 3 --body-file {workspace / 'verdict.md'}"):
                with self.subTest(command=command):
                    answer = self.decision(command, workspace=workspace)
                    self.assertEqual(answer["decision"], "deny")
                    self.assertIn("REVIEW-VERDICT", answer["reason"])
            # The call's own cwd is relative to the workspace, and the file is read from there.
            (workspace / "sub").mkdir()
            (workspace / "sub" / "v.md").write_text("REVIEW-VERDICT: CHANGES\n")
            answer = self.decision("gh pr comment 3 --body-file v.md", tool_cwd="sub",
                                   workspace=workspace)
            self.assertEqual(answer["decision"], "deny")
            self.assertIsNone(self.decision("gh pr comment 3 --body-file plain.md",
                                            workspace=workspace))

    def test_a_body_file_outside_the_workspace_is_never_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            outside = Path(tmp, "outside")
            workspace = Path(tmp, "workspace")
            outside.mkdir()
            workspace.mkdir()
            (outside / "verdict.md").write_text("REVIEW-VERDICT: APPROVE\n")
            (workspace / "link.md").symlink_to(outside / "verdict.md")
            for path in ("../outside/verdict.md", "link.md"):
                with self.subTest(path=path):
                    answer = self.decision(f"gh pr comment 3 --body-file {path}",
                                           workspace=workspace)
                    self.assertEqual(answer["decision"], "deny")
                    self.assertIn("cannot be read", answer["reason"])

    def test_a_body_file_symlink_loop_is_denied_as_unreadable(self):
        # Path.resolve() raises RuntimeError on a loop before Python 3.13 (#629).
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            (workspace / "a.md").symlink_to(workspace / "b.md")
            (workspace / "b.md").symlink_to(workspace / "a.md")
            answer = self.decision("gh pr comment 3 --body-file a.md", workspace=workspace)
            self.assertEqual(answer["decision"], "deny")
            self.assertIn("cannot be read", answer["reason"])

    def test_other_tools_get_no_opinion(self):
        for tool in ("write_file", "read_file", "delegate_task", "Bash",
                     "mcp__srv__run_command", None):
            with self.subTest(tool=tool):
                result = run_adapter(neo_payload("docker compose down", tool=tool))
                self.assertEqual((result.returncode, result.stdout), (0, ""))

    def test_malformed_input_exits_non_zero(self):
        for stdin in ("{bad", "", "[]", json.dumps({"tool_name": "run_command"}),
                      json.dumps({"tool_name": "run_command", "tool_input": {}}),
                      json.dumps({"tool_name": "run_command", "tool_input": {"command": 7}})):
            with self.subTest(stdin=stdin):
                result = run_adapter(stdin)
                self.assertEqual(result.returncode, 2)
                self.assertEqual(result.stdout, "")
                self.assertIn("failing closed", result.stderr)

    def test_a_broken_project_policy_exits_non_zero(self):
        # A copy of the policy directory with a broken project_policy.py (template ADR 0009).
        with tempfile.TemporaryDirectory() as tmp:
            copy = Path(tmp) / "policy"
            copy.mkdir()
            for name in ("policy.py", "adapter_neo.py"):
                (copy / name).write_text((POLICY_DIR / name).read_text())
            (copy / "project_policy.py").write_text("this is not python\n")
            payload = {"tool_name": "run_command", "tool_input": {"command": "git status"},
                       "cwd": tmp}
            result = subprocess.run([sys.executable, str(copy / "adapter_neo.py")],
                                    input=json.dumps(payload), capture_output=True, text=True,
                                    timeout=60, check=False)
            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)


class NeoReviewScriptTest(unittest.TestCase):
    """#1205: the adapter passes the policy the `is_script` predicate the Claude adapter builds
    (adapter_claude.script_predicate, template ADR 0021) for the command's own directory, so a
    `review_commands` entry naming a repository script is judged as under Claude Code once a
    payload names an agent; without that predicate the policy judges as before."""

    REVIEW_SCRIPT = "python3 scripts/rule_repeats.py"

    def setUp(self):
        config = dict(policy.load_config())
        config.update(read_only_agents=["reviewer"], review_commands=[self.REVIEW_SCRIPT])
        self.config = config
        patch = mock.patch.object(policy, "load_config", return_value=config)
        patch.start()
        self.addCleanup(patch.stop)
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        subprocess.run(["git", "init", "-q", str(tmp)], check=True)
        (tmp / "scripts").mkdir()
        (tmp / "scripts" / "rule_repeats.py").write_text("print('ok')\n", encoding="utf-8")
        self.checkout = tmp

    def judged(self):
        """The adapter's result on REVIEW_SCRIPT and the keywords it passed the policy."""
        with mock.patch.object(policy, "evaluate_in_time",
                               wraps=policy.evaluate_in_time) as evaluate:
            result = run_adapter(neo_payload(self.REVIEW_SCRIPT, workspace=self.checkout))
        return result, evaluate.call_args.kwargs

    def reviewer_action(self, is_script):
        return policy.evaluate(self.REVIEW_SCRIPT, self.config, agent="reviewer",
                               is_script=is_script).action

    def test_the_adapter_passes_the_claude_adapters_is_script(self):
        import adapter_claude
        result, kwargs = self.judged()
        # The payload names no agent: the main session's answer is unchanged (no opinion).
        self.assertEqual((result.returncode, result.stdout), (0, ""), result.stderr)
        is_script = kwargs.get("is_script")
        self.assertIsNotNone(is_script)
        self.assertTrue(is_script("scripts/rule_repeats.py"))
        self.assertFalse(is_script("scripts/missing.py"))
        claude = adapter_claude.script_predicate(str(self.checkout))
        self.assertEqual(self.reviewer_action(is_script), self.reviewer_action(claude))
        self.assertEqual(self.reviewer_action(is_script), "allow")

    def test_without_the_script_predicate_a_review_script_is_judged_as_before(self):
        with mock.patch.dict(sys.modules, {"adapter_claude": None}):
            result, kwargs = self.judged()
        self.assertEqual((result.returncode, result.stdout), (0, ""), result.stderr)
        self.assertIsNone(kwargs.get("is_script"))
        self.assertEqual(self.reviewer_action(kwargs.get("is_script")), "deny")


class NeoEvaluationBudgetTest(unittest.TestCase):
    def setUp(self):
        import adapter_neo
        self.adapter = adapter_neo
        saved = (policy.evaluate, policy.EVALUATION_BUDGET)
        self.addCleanup(self.restore, saved)

    @staticmethod
    def restore(saved):
        policy.evaluate, policy.EVALUATION_BUDGET = saved

    def run_main(self, stdin):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch("sys.stdin", io.StringIO(stdin)), \
                mock.patch("sys.stdout", out), mock.patch("sys.stderr", err):
            code = self.adapter.main()
        return code, out.getvalue(), err.getvalue()

    def test_an_evaluation_past_the_budget_is_denied(self):
        def slow(*args, **kwargs):
            time.sleep(2)
            return policy.Decision("allow")
        policy.evaluate, policy.EVALUATION_BUDGET = slow, 0.2
        start = time.monotonic()
        code, out, _ = self.run_main(neo_payload("git status"))
        self.assertEqual((code, json.loads(out)["decision"]), (0, "deny"))
        self.assertIn("too complex for the policy to judge in time", json.loads(out)["reason"])
        self.assertLess(time.monotonic() - start, 1.5)

    def test_an_error_in_the_evaluation_exits_non_zero(self):
        def broken(*args, **kwargs):
            raise RecursionError("deep")
        policy.evaluate = broken
        code, out, err = self.run_main(neo_payload("git status"))
        self.assertEqual((code, out), (2, ""))
        self.assertIn("failing closed", err)


class NeoRecordsTest(unittest.TestCase):
    """Each deny or ask leaves one record (#584), written after the answer."""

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

    def bounded(self, stdin, cwd=REPO_ROOT, env=None):
        """Run the adapter as a real process that must answer within 5 s."""
        try:
            return run_adapter(stdin, cwd=cwd, env=env, in_process=False, timeout=5)
        except subprocess.TimeoutExpired:
            self.fail("adapter_neo.py did not answer within 5 s")

    def test_a_deny_and_an_ask_are_recorded(self):
        run_adapter(neo_payload("docker compose down"))
        run_adapter(neo_payload("gh pr merge 3"))
        run_adapter(neo_payload("git status"))
        records = self.records()
        self.assertEqual([(r["record"], r["action"], r["runtime"], r["agent_type"], r["command"])
                          for r in records],
                         [("decision", "deny", "neo", None, "docker compose down"),
                          ("decision", "ask", "neo", None, "gh pr merge 3")])
        self.assertTrue(all(r["reason"] for r in records))

    def test_a_fifo_at_the_records_path_does_not_delay_the_answer(self):
        # A FIFO blocks a plain open() for writing until a reader comes; Neo would deny on the
        # hook's timeout, so a hanging record would turn an ask into a deny.
        os.mkfifo(self.file)
        result = self.bounded(neo_payload("docker compose down"))
        self.assertEqual(json.loads(result.stdout)["decision"], "deny")
        result = self.bounded(neo_payload("gh pr merge 3"))
        self.assertEqual(json.loads(result.stdout)["decision"], "ask")

    def test_a_record_error_of_any_kind_changes_no_decision(self):
        with mock.patch.object(session_records, "record_decision", side_effect=SystemExit(9)):
            result = run_adapter(neo_payload("gh pr merge 3"))
        self.assertEqual(result.returncode, 0)
        self.assertEqual(json.loads(result.stdout)["decision"], "ask")
        self.file.mkdir()  # open() fails on a directory
        result = run_adapter(neo_payload("docker compose down"), in_process=False)
        self.assertEqual((result.returncode, json.loads(result.stdout)["decision"]), (0, "deny"))

    def test_records_go_to_the_workspace_never_to_the_commands_cwd(self):
        # The call's own `cwd` is the agent's choice; the record stays in the workspace's main
        # checkout and never creates state in another repository (#605).
        project, other = Path(tempfile.mkdtemp()), Path(tempfile.mkdtemp())
        for path in (project, other):
            self.addCleanup(shutil.rmtree, path)
            subprocess.run(["git", "init", "-q", str(path)], check=True)
        env = {k: v for k, v in os.environ.items() if k != session_records.ENV_FILE}
        result = self.bounded(neo_payload("docker compose down", tool_cwd=str(other),
                                          workspace=project), cwd=project, env=env)
        self.assertEqual(json.loads(result.stdout)["decision"], "deny")
        self.assertTrue((project / session_records.RECORDS_FILE).is_file())
        self.assertFalse((other / ".agents").exists())


@runtime_table.skip_unless_listed("neo")
class NeoProjectHookFileTest(unittest.TestCase):
    """The template's `.neo/config.toml`, which the installer writes once into a project that
    lists the runtime (`runtimes`, #745); the path comes from the installer's runtime table."""

    def config(self):
        hook_file = REPO_ROOT / runtime_table.files("neo", "project")[0]
        return tomllib.loads(hook_file.read_text(encoding="utf-8"))

    def test_the_policy_hook_is_required_and_runs_the_adapter(self):
        hooks = self.config()["hooks"]
        self.assertIs(hooks["required"], True)
        self.assertEqual(hooks["pre_tool_use"],
                         [{"command": "python3", "args": [".agents/policy/adapter_neo.py"]}])

    def test_only_the_policy_hook_is_registered(self):
        hooks = self.config()["hooks"]
        self.assertEqual(set(hooks), {"required", "pre_tool_use"})

    def test_the_hook_command_runs_from_the_workspace(self):
        # Neo runs hooks in the workspace: the relative path must resolve from the root, here a
        # root holding a copy of the policy without the project's file (#1350).
        hook = self.config()["hooks"]["pre_tool_use"][0]
        root = policy_isolation.policy_copy().parents[1]
        result = subprocess.run([sys.executable, *hook["args"]], input=neo_payload("git merge x"),
                                capture_output=True, text=True, cwd=root, timeout=30)
        self.assertEqual(json.loads(result.stdout)["decision"], "deny", result.stderr)


if __name__ == "__main__":
    unittest.main()
