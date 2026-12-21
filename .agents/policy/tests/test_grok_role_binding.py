"""A role started by scripts/agent_launch.py is bound on the Grok Build path (#1385).

The launcher starts the role with AGENT_ROLE, AGENT_LAUNCH_ID and AGENTS_HOOK_ROOT set and
appends a launch record with its own pid (template ADR 0063). A Grok hook gets the environment
of the process that started `grok`, and that process is among the hook's ancestors
(fixtures/grok/hook-ancestry.json, captured on 2026-12-14). adapter_grok.py binds the role with
role_binding.bind_role: a bound role is the agent of both PreToolUse entries, markers that no record binds deny the
call, and without a marker the call is judged as before (`subagentType`, else the main
session).

No test starts a runtime or the launcher: each writes a launch record in a scratch git
checkout and stands in for the process checks.

Run: python3 -m unittest discover -s .agents/policy/tests -p 'test_grok_role_binding.py'
"""
import ast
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
FIXTURE = Path(__file__).resolve().parent / "fixtures" / "grok" / "hook-ancestry.json"
sys.path.insert(0, str(POLICY_DIR))

import policy  # noqa: E402
import policy_isolation  # noqa: E402
import role_binding  # noqa: E402
import session_records  # noqa: E402
from script_harness import run_script as run_in_process  # noqa: E402

MARKERS = ("AGENT_ROLE", "AGENT_LAUNCH_ID", "AGENTS_HOOK_ROOT")
LAUNCH_ID = "cd" * 8
VERDICT_BODY = "REVIEW-VERDICT: APPROVE\nREVIEWED-HEAD: abc1234def56\n"
VERDICT_CMD = "gh pr comment 3 --body-file verdict.md"


def setUpModule():
    # The adapter run in process judges the template's rules, never a project's file (#1314).
    policy_isolation.isolate_project_policy()
    records = tempfile.TemporaryDirectory()
    patcher = mock.patch.dict(os.environ, {session_records.ENV_FILE:
                                           str(Path(records.name) / "records.jsonl")})
    patcher.start()
    unittest.addModuleCleanup(records.cleanup)
    unittest.addModuleCleanup(patcher.stop)
    for name in MARKERS:
        os.environ.pop(name, None)


def grok_payload(checkout, command=None, tool="run_terminal_command", tool_input=None,
                 subagent=None):
    """A Grok PreToolUse payload in the user guide's wire shape (test_adapter_grok.py)."""
    tool_input = tool_input if tool_input is not None else {"command": command}
    payload = {"hookEventName": "pre_tool_use", "hook_event_name": "PreToolUse",
               "sessionId": "session-0", "cwd": str(checkout), "workspaceRoot": str(checkout),
               "toolName": tool, "tool_name": tool, "toolInput": tool_input,
               "tool_input": tool_input, "toolUseId": "call-0", "toolInputTruncated": False}
    if subagent is not None:
        payload["subagentType"] = subagent
    return json.dumps(payload)


class GrokBindingCase(unittest.TestCase):
    """A scratch checkout, a launch record in it, and the adapter run in process."""

    def setUp(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        self.checkout = tmp / "checkout"
        subprocess.run(["git", "init", "-q", str(self.checkout)], check=True)
        config = dict(policy.load_config())
        config.update(read_only_agents=["reviewer"], review_agents=["reviewer"],
                      verdict_provenance=True)
        patch = mock.patch.object(policy, "load_config", return_value=config)
        patch.start()
        self.addCleanup(patch.stop)

    def write_launch(self, role="reviewer", launch_id=LAUNCH_ID, launcher_pid=None):
        path = self.checkout / ".git" / policy.LAUNCH_RECORD
        path.parent.mkdir(parents=True, exist_ok=True)
        record = {"id": launch_id, "role": role, "pr": 3, "base": "dev",
                  "head_at_start": "abc1234", "worktree": str(self.checkout),
                  "launcher_pid": os.getpid() if launcher_pid is None else launcher_pid,
                  "time": "2026-12-14T00:00:00Z"}
        path.write_text(json.dumps(record) + "\n", encoding="utf-8")

    def process_checks(self, alive=True, ancestor=True):
        """Stand in for the live checks: the launcher pid is alive and an ancestor."""
        for patch in (mock.patch.object(role_binding, "_pid_alive", return_value=alive),
                      mock.patch.object(role_binding, "ancestors",
                                        return_value={os.getpid(), 42} if ancestor
                                        else {os.getpid()})):
            patch.start()
            self.addCleanup(patch.stop)

    def env(self, **markers):
        env = {k: v for k, v in os.environ.items() if k not in MARKERS}
        env.update(markers)
        return env

    def launched(self, role="reviewer", launch_id=LAUNCH_ID, hook_root=None):
        return self.env(AGENT_ROLE=role, AGENT_LAUNCH_ID=launch_id,
                        AGENTS_HOOK_ROOT=str(hook_root or REPO_ROOT))

    def run_grok(self, payload, env, args=()):
        return run_in_process(POLICY_DIR / "adapter_grok.py", args, input=payload,
                              cwd=self.checkout, env=env)

    def answer(self, result):
        return json.loads(result.stdout) if result.stdout.strip() else None

    def verdicts(self):
        path = self.checkout / ".git" / policy.VERDICT_RECORD
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


class GrokBoundRoleTest(GrokBindingCase):
    """AC1: a launched role with a valid launch record is the agent of the Grok call."""

    def test_a_bound_reviewer_posts_and_records_a_verdict(self):
        (self.checkout / "verdict.md").write_text(VERDICT_BODY, encoding="utf-8")
        self.write_launch()
        self.process_checks()
        result = self.run_grok(grok_payload(self.checkout, VERDICT_CMD), self.launched())
        self.assertEqual((result.returncode, result.stdout), (0, ""), result.stderr)
        [entry] = self.verdicts()
        self.assertEqual((entry["verdict"], entry["head"], entry["agent_type"],
                          entry["agent_id"], entry["runtime"]),
                         ("APPROVE", "abc1234def56", "reviewer", LAUNCH_ID, "grok"))

    def test_a_bound_reviewer_is_held_to_the_read_only_allowlist(self):
        self.write_launch()
        self.process_checks()
        comment = self.run_grok(grok_payload(self.checkout, "gh pr comment 3 --body note"),
                                self.launched())
        self.assertEqual((comment.returncode, comment.stdout), (0, ""), comment.stderr)
        commit = self.run_grok(grok_payload(self.checkout, "git commit -m x"), self.launched())
        self.assertEqual(commit.returncode, 2, commit.stdout + commit.stderr)
        self.assertEqual(self.answer(commit)["decision"], "deny")

    def test_a_bound_reviewer_is_denied_every_file_write(self):
        self.write_launch()
        self.process_checks()
        for tool in ("write", "search_replace", "Delete"):
            with self.subTest(tool=tool):
                payload = grok_payload(self.checkout, tool=tool,
                                       tool_input={"file_path": "notes.md"})
                result = self.run_grok(payload, self.launched(), args=("file-tools",))
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                answer = self.answer(result)
                self.assertEqual(answer["decision"], "deny")
                self.assertIn("reviewer", answer["reason"])

    def test_a_bound_implementer_writes_an_ordinary_file(self):
        self.write_launch(role="implementer")
        self.process_checks()
        payload = grok_payload(self.checkout, tool="write", tool_input={"file_path": "notes.md"})
        result = self.run_grok(payload, self.launched(role="implementer"), args=("file-tools",))
        self.assertEqual((result.returncode, result.stdout), (0, ""), result.stderr)

    def test_the_bound_role_outranks_a_subagent_type(self):
        # The role a launch record binds is the agent, whatever subagent the session starts.
        self.write_launch()
        self.process_checks()
        payload = grok_payload(self.checkout, "git commit -m x", subagent="implementer")
        result = self.run_grok(payload, self.launched())
        self.assertEqual(self.answer(result)["decision"], "deny")


class GrokFailedBindingTest(GrokBindingCase):
    """AC2: launch markers that no launch record binds deny the call, naming the failure."""

    def assert_binding_denied(self, env, failure, command="git status", args=()):
        if args:
            payload = grok_payload(self.checkout, tool="write",
                                   tool_input={"file_path": "notes.md"})
        else:
            payload = grok_payload(self.checkout, command)
        result = self.run_grok(payload, env, args=args)
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        answer = self.answer(result)
        self.assertEqual(answer["decision"], "deny")
        self.assertIn("launched role cannot be bound", answer["reason"])
        self.assertIn(failure, answer["reason"])
        self.assertIn("template ADR 0063", answer["reason"])
        return answer["reason"]

    def test_markers_without_a_launch_record_deny_both_entries(self):
        self.process_checks()
        for args in ((), ("file-tools",)):
            with self.subTest(args=args):
                self.assert_binding_denied(self.launched(), "no launch record", args=args)

    def test_a_verdict_post_without_a_binding_is_denied_and_not_recorded(self):
        (self.checkout / "verdict.md").write_text(VERDICT_BODY, encoding="utf-8")
        self.process_checks()
        self.assert_binding_denied(self.launched(), "no launch record", command=VERDICT_CMD)
        self.assertEqual(self.verdicts(), [])

    def test_a_record_for_another_role_or_launch_denies(self):
        self.process_checks()
        self.write_launch(role="implementer")
        self.assert_binding_denied(self.launched(), "no launch record")
        self.write_launch(launch_id="ef" * 8)
        self.assert_binding_denied(self.launched(), "no launch record")

    def test_a_dead_launcher_denies(self):
        self.write_launch(launcher_pid=999999)
        self.process_checks(alive=False)
        self.assert_binding_denied(self.launched(), "is not alive")

    def test_a_launcher_outside_the_hook_ancestry_denies(self):
        # Another process tree, or a shared daemon that runs hooks outside the launcher's tree.
        self.write_launch(launcher_pid=4242)
        self.process_checks(ancestor=False)
        self.assert_binding_denied(self.launched(), "not an ancestor")

    def test_an_adapter_outside_the_hook_root_denies(self):
        other = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, other)
        self.write_launch()
        self.process_checks()
        self.assert_binding_denied(self.launched(hook_root=other), "AGENTS_HOOK_ROOT")

    def test_one_marker_alone_denies(self):
        self.write_launch()
        self.process_checks()
        for markers in ({"AGENT_ROLE": "reviewer"}, {"AGENT_LAUNCH_ID": LAUNCH_ID}):
            with self.subTest(markers=markers):
                self.assert_binding_denied(self.env(**markers), "AGENT_ROLE and AGENT_LAUNCH_ID")

    def test_a_failed_binding_is_never_judged_as_the_main_session(self):
        # The main session may commit; markers that no record binds may not.
        self.process_checks()
        self.assert_binding_denied(self.launched(), "no launch record", command="git commit -m x")


class GrokHookAncestryFixtureTest(unittest.TestCase):
    """AC2: the capture of 2026-12-14 shows the process that starts `grok -p` among the hook's
    ancestors, so the ancestry check binds a launcher there and fails one outside it."""

    def setUp(self):
        self.fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
        self.chain = self.fixture["chain"]

    def test_the_capture_links_each_process_to_its_parent(self):
        self.assertEqual(self.chain[0]["comm"], "python3")
        for child, parent in zip(self.chain, self.chain[1:]):
            self.assertEqual(child["ppid"], parent["pid"])
        names = [entry["comm"] for entry in self.chain]
        self.assertLess(names.index("grok"), names.index("launcher"))
        self.assertNotIn(None, [self.fixture["env"].get("GROK_SESSION_ID")])
        self.assertTrue({"GROK_SESSION_ID", "GROK_WORKSPACE_ROOT"}
                        <= set(self.fixture["env_keys"]))
        # No marker was set by hand (template ADR 0063).
        self.assertEqual([self.fixture["env"][name] for name in MARKERS], [None] * 3)

    def bind(self, checkout, launcher_pid):
        path = checkout / ".git" / policy.LAUNCH_RECORD
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"id": LAUNCH_ID, "role": "reviewer",
                                    "launcher_pid": launcher_pid}) + "\n", encoding="utf-8")
        captured = {entry["pid"] for entry in self.chain[1:]}
        env = {"AGENT_ROLE": "reviewer", "AGENT_LAUNCH_ID": LAUNCH_ID,
               "AGENTS_HOOK_ROOT": str(REPO_ROOT)}
        with mock.patch.dict(os.environ, env), \
                mock.patch.object(role_binding, "_pid_alive", return_value=True), \
                mock.patch.object(role_binding, "ancestors", return_value=captured):
            return role_binding.bind_role(str(checkout), POLICY_DIR / "adapter_grok.py")

    def test_the_captured_launcher_binds_and_a_process_outside_the_chain_does_not(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        subprocess.run(["git", "init", "-q", str(tmp)], check=True)
        launcher = next(entry["pid"] for entry in self.chain if entry["comm"] == "launcher")
        self.assertEqual(self.bind(tmp, launcher), ("reviewer", None))
        role, failure = self.bind(tmp, 31337)  # a daemon outside the captured ancestry
        self.assertIsNone(role)
        self.assertIn("not an ancestor", failure)


class GrokUnlaunchedTest(GrokBindingCase):
    """AC3: without a launch marker the call is judged as on the base, and no binding is
    attempted."""

    def no_binding(self):
        patch = mock.patch.object(role_binding, "bind_role",
                                  side_effect=AssertionError("bind_role called"))
        bind = patch.start()
        self.addCleanup(patch.stop)
        return bind

    def test_the_main_session_is_judged_as_before(self):
        bind = self.no_binding()
        self.write_launch()  # a record alone binds nothing
        for env in (self.env(), self.env(AGENTS_HOOK_ROOT=str(REPO_ROOT))):
            with self.subTest(env=sorted(set(env) & set(MARKERS))):
                result = self.run_grok(grok_payload(self.checkout, "git commit -m x"), env)
                self.assertEqual((result.returncode, result.stdout), (0, ""), result.stderr)
        bind.assert_not_called()

    def test_a_subagent_type_is_the_agent_without_a_marker(self):
        bind = self.no_binding()
        result = self.run_grok(grok_payload(self.checkout, "git commit -m x",
                                            subagent="reviewer"), self.env())
        self.assertEqual(self.answer(result)["decision"], "deny")
        payload = grok_payload(self.checkout, tool="write", tool_input={"file_path": "notes.md"},
                               subagent="reviewer")
        result = self.run_grok(payload, self.env(), args=("file-tools",))
        self.assertEqual(self.answer(result)["decision"], "deny")
        bind.assert_not_called()


class GrokSharedHelpersTest(unittest.TestCase):
    """AC5: the helpers the adapter shares live in hook_io.py."""

    def imported_modules(self, name):
        tree = ast.parse((POLICY_DIR / name).read_text(encoding="utf-8"))
        modules = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                modules.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                modules.add(node.module)
        return modules

    def test_the_grok_adapter_imports_hook_io(self):
        self.assertIn("hook_io", self.imported_modules("adapter_grok.py"))

    def test_the_adapter_reads_a_temporary_file_through_hook_io(self):
        import adapter_grok
        import hook_io
        self.assertIs(adapter_grok.read_temporary_file, hook_io.read_temporary_file)


if __name__ == "__main__":
    unittest.main()
