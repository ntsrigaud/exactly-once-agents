"""Contract tests for the Grok Build adapter, adapter_grok.py, and its project hook file.

Grok Build's hook contract (docs.x.ai/build/features/hooks, "The script contract"): "The event
arrives as JSON on stdin, including `hookEventName`, `sessionId`, `cwd`, `workspaceRoot`, and
for tool events `toolName` and `toolInput`." A PreToolUse hook denies with
`{"decision": "deny", "reason": ...}` on stdout; "Exit code 0 allows, exit code 2 denies.
Everything else — timeouts, crashes, malformed output — is fail-open". An ask answers
`{"decision": "ask"}` and exits 2, which keeps the gate blocked (#1126).
Neither runtime is installed on the test host: these tests feed the documented payloads, in the
wire shape of the Grok user guide's Hooks chapter (Writing Hook Scripts, Input; #1121).

Run: python3 -m unittest discover -s .agents/policy/tests -v
"""
import copy
import io
import json
import os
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
    # A launched role's markers would bind or deny every call (#1385): these tests judge the
    # calls of an unlaunched session, also when a launched role runs them (#1206).
    for name in ("AGENT_ROLE", "AGENT_LAUNCH_ID", "AGENTS_HOOK_ROOT"):
        os.environ.pop(name, None)


# The Grok edit tools a file-tool matcher selects (#1213), from the guide's Tool Name Aliases:
# "`Edit`, `Write`, and `MultiEdit` → `search_replace`"; "On the daemon route, a file tool's
# event names `read_file`, `grep`, `search_replace` or `write`"; "`StrReplace` and
# `EditNotebook` → `search_replace` and `hashline_edit`".
GROK_EDIT_TOOLS = ("search_replace", "hashline_edit", "write", "StrReplace", "EditNotebook")
# The command of each entry, anchored on AGENTS_HOOK_ROOT (#1385
# AC4): a launched role runs the main checkout's adapter, and any other session the
# workspace root's, where a Grok hook runs. The argument gives the file-tool entry a command of
# its own (template ADR 0068), so the installer can add it beside the shell entry.
COMMAND = 'python3 "${AGENTS_HOOK_ROOT:-.}/.agents/policy/adapter_grok.py"'
FILE_TOOLS_COMMAND = COMMAND + " file-tools"


def without_hook_root():
    """The environment of a hook command run from the policy copy: without AGENTS_HOOK_ROOT,
    which would start that checkout's adapter instead of the copy's (#1350 AC1)."""
    return {k: v for k, v in os.environ.items() if k != "AGENTS_HOOK_ROOT"}


def adapter_handlers(entry):
    """The handlers of a hook-file entry that run the template adapter, in either form: a
    project may add its own handlers beside them, which `install.sh --update` keeps (#1344)."""
    return [handler for handler in entry["hooks"]
            if ".agents/policy/adapter_grok.py" in handler["command"]]
# The tools the command entry's matcher names (#1177 AC1): the shell tool, by the matcher name
# the guide's Tool Name Aliases give it (`Bash` -> `run_terminal_command`), and the four other
# tools that run a command. No live payload of those four is recorded.
COMMAND_MATCHER_TOOLS = ("Bash", "monitor", "workflow", "scheduler_create",
                         "kill_command_or_subagent")

# Grok Build's snake_case event value and the PascalCase value of its Claude alias.
CLAUDE_EVENTS = {"pre_tool_use": "PreToolUse", "post_tool_use": "PostToolUse", "stop": "Stop",
                 "subagent_stop": "SubagentStop", "session_start": "SessionStart"}


def grok_payload(command, tool="run_terminal_command", event="pre_tool_use", cwd=None,
                 workspace=REPO_ROOT, tool_input=None):
    """The payload Grok Build sends to a hook (#1121): camelCase keys with the snake_case
    aliases, `hookEventName` in Grok's snake_case and `hook_event_name` in Claude's PascalCase,
    as the user guide's Hooks chapter (Writing Hook Scripts, Input) shows."""
    tool_input = tool_input if tool_input is not None else {"command": command}
    payload = {
        "hookEventName": event,
        "hook_event_name": CLAUDE_EVENTS.get(event, event),
        "sessionId": "session-0",
        "session_id": "session-0",
        "cwd": str(cwd if cwd is not None else workspace),
        "workspaceRoot": None if workspace is None else str(workspace),
        "permissionMode": "default",
        "permission_mode": "default",
        "toolName": tool,
        "tool_name": tool,
        "toolInput": tool_input,
        "tool_input": tool_input,
        "toolUseId": "call-0",
        "tool_use_id": "call-0",
        "toolInputTruncated": False,
        "timestamp": "2026-12-07T12:00:00Z",
    }
    return json.dumps(payload)


def run_adapter(stdin, cwd=REPO_ROOT, env=None, in_process=True, timeout=30,
                script="adapter_grok.py", args=()):
    """Run `script`: in process, or as a real process from a copy of the policy directory
    without the project's file (#1350)."""
    if in_process:
        return run_in_process(POLICY_DIR / script, args, input=stdin, cwd=cwd, env=env)
    return subprocess.run([sys.executable, str(policy_isolation.policy_copy() / script), *args],
                          input=stdin, capture_output=True, text=True, cwd=cwd, env=env,
                          timeout=timeout)


def file_payload(tool, tool_input, workspace=REPO_ROOT, cwd=None, subagent=None, alias_only=False,
                 event="pre_tool_use"):
    """A Grok file-tool call in the guide's wire shape (#1213): `toolInput` and its snake_case
    alias `tool_input`, or only the alias; `subagentType` names the subagent ("Subagent identity
    is `subagentType`, not `agent_type`", Writing Hook Scripts)."""
    payload = json.loads(grok_payload("", tool=tool, event=event, cwd=cwd, workspace=workspace,
                                      tool_input=tool_input))
    if alias_only:
        del payload["toolInput"]
    if subagent is not None:
        payload["subagentType"] = subagent
    return json.dumps(payload)


def run_file_tools(stdin, **kwargs):
    """The adapter as the file-tool entry runs it: `adapter_grok.py file-tools`."""
    return run_adapter(stdin, args=("file-tools",), **kwargs)


class GrokAdapterTest(unittest.TestCase):
    def blocked(self, command, **kwargs):
        """The deny answer for `command`: exit 2 and a JSON deny, both of which block."""
        result = run_adapter(grok_payload(command, **kwargs))
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        answer = json.loads(result.stdout)
        self.assertEqual(set(answer), {"decision", "reason"})
        self.assertEqual(answer["decision"], "deny")
        return answer["reason"]

    def asked(self, command, **kwargs):
        """The ask answer for `command` (#1126 AC3): `{"decision": "ask"}` with its reason, the
        reason on stderr, and exit 2, which keeps the gate blocked."""
        result = run_adapter(grok_payload(command, **kwargs))
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        answer = json.loads(result.stdout)
        self.assertEqual(answer, {"decision": "ask", "reason": answer.get("reason")})
        self.assertEqual(result.stderr.strip(), answer["reason"])
        return answer["reason"]

    def no_opinion(self, stdin):
        result = run_adapter(stdin)
        self.assertEqual((result.returncode, result.stdout), (0, ""), result.stderr)

    def test_deny_exits_2_with_a_json_deny_and_the_reason(self):
        reason = self.blocked("docker compose down")
        self.assertIn("Blocked by repository policy", reason)
        self.assertIn("docker compose", reason)
        self.assertIn("Blocked by repository policy", self.blocked("git merge feature"))

    def test_ask_answers_ask_and_exits_2_so_the_gate_stays_blocked(self):
        # #1126 AC3. The user guide (Hooks, Output): "Ask the user: `{"decision": "ask", "reason":
        # ...}`", "An `allow`, `ask` or `defer` reply does not lift an exit-2 deny", and "At exit
        # 2, a `deny` reply's reason replaces stderr as the deny message", so an ask's message is
        # stderr. An ask with exit 0 would reach the permission prompt, which a client in
        # always-approve mode answers itself: exit 2 keeps the human gate with the user.
        reason = self.asked("gh pr merge 3")
        self.assertIn("confirmation", reason)
        self.assertIn("run it yourself", reason)
        self.assertNotIn("Blocked by repository policy", reason)

    def test_allow_says_nothing_and_never_grants_permission(self):
        for command in ("git status", "echo hello"):
            with self.subTest(command=command):
                self.no_opinion(grok_payload(command))

    def test_a_real_process_answers_by_the_contract(self):
        result = run_adapter(grok_payload("docker compose down"), in_process=False)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertEqual(json.loads(result.stdout)["decision"], "deny")
        result = run_adapter(grok_payload("git status"), in_process=False)
        self.assertEqual((result.returncode, result.stdout), (0, ""))

    def test_the_shell_tool_is_judged_by_its_name_or_its_command_field(self):
        # Grok's shell tool is `run_terminal_command`; the matcher "Bash" maps to it, and the
        # preset alias names it `Shell` (user guide, Hooks, Tool Name Aliases).
        for tool in ("run_terminal_command", "Bash", "Shell"):
            with self.subTest(tool=tool):
                self.blocked("docker compose down", tool=tool)

    def test_a_call_without_a_command_is_denied(self):
        # The `Bash` matcher selects the shell tool; a call that reaches the hook with no
        # command to judge (an unknown field name, or another tool the matcher catches) is
        # blocked rather than let through unjudged. The live check records the real keys.
        for tool, tool_input in (("read_file", {"target_file": "README.md"}),
                                 ("search_replace", {"file_path": "a.py", "old_string": "x",
                                                     "new_string": "y"}),
                                 ("run_terminal_command", {"cmd": "docker compose down"}),
                                 ("Read", {"file_path": "README.md"}), ("spawn_subagent", {})):
            with self.subTest(tool=tool):
                result = run_adapter(grok_payload("", tool=tool, tool_input=tool_input))
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                answer = json.loads(result.stdout)
                self.assertEqual(answer["decision"], "deny")
                self.assertIn("no shell command", answer["reason"])

    def test_other_events_get_no_opinion(self):
        for event in ("post_tool_use", "stop", "subagent_stop", "session_start"):
            with self.subTest(event=event):
                self.no_opinion(grok_payload("docker compose down", event=event))

    def test_global_options_and_keywords_do_not_hide_a_gate(self):
        self.blocked("git -C . merge feature")
        self.assertIn("confirmation", self.asked("if true; then gh pr merge 3; fi"))

    def test_staging_a_directory_is_judged_from_the_commands_cwd(self):
        self.blocked("git add .agents")
        self.no_opinion(grok_payload("git add README.md"))
        self.assertFalse((REPO_ROOT / "policy").exists())
        self.assertIn("Directory-level staging",
                      self.blocked("git add policy", cwd=REPO_ROOT / ".agents"))

    def test_a_payload_without_a_workspace_is_still_judged(self):
        self.blocked("docker compose down", workspace=None, cwd=REPO_ROOT)

    def test_a_call_without_subagent_type_is_judged_as_the_main_session(self):
        # No `subagentType`: a verdict line is denied as for the main session (#1126).
        self.assertIn("REVIEW-VERDICT",
                      self.blocked('gh pr comment 3 --body "REVIEW-VERDICT: APPROVE"'))

    def test_a_relative_body_file_is_read_only_inside_the_workspace(self):
        # An absolute path under a temporary directory is read too: SharedTemporaryReaderTest.
        with tempfile.TemporaryDirectory() as tmp:
            outside, workspace = Path(tmp, "outside"), Path(tmp, "workspace")
            outside.mkdir()
            workspace.mkdir()
            (workspace / "verdict.md").write_text("REVIEW-VERDICT: APPROVE\n")
            (workspace / "plain.md").write_text("a note\n")
            (outside / "verdict.md").write_text("REVIEW-VERDICT: APPROVE\n")
            (workspace / "link.md").symlink_to(outside / "verdict.md")
            self.assertIn("REVIEW-VERDICT", self.blocked(
                "gh pr comment 3 --body-file verdict.md", workspace=workspace))
            self.no_opinion(grok_payload("gh pr comment 3 --body-file plain.md",
                                         workspace=workspace))
            for path in ("../outside/verdict.md", "link.md"):
                with self.subTest(path=path):
                    self.assertIn("cannot be read", self.blocked(
                        f"gh pr comment 3 --body-file {path}", workspace=workspace))

    def test_malformed_input_exits_2_with_a_json_deny(self):
        shell = {"hookEventName": "pre_tool_use", "hook_event_name": "PreToolUse",
                 "toolName": "run_terminal_command", "tool_name": "run_terminal_command",
                 "toolInputTruncated": False}
        for stdin in ("{bad", "", "[]", json.dumps({"toolName": "run_terminal_command"})):
            with self.subTest(stdin=stdin):
                result = run_adapter(stdin)
                self.assertEqual(result.returncode, 2)
                self.assertEqual(json.loads(result.stdout)["decision"], "deny")
                self.assertIn("failing closed", result.stderr)
        # A shell call whose command cannot be read is the policy's deny (#1405 AC2).
        for stdin in (json.dumps(shell), json.dumps({**shell, "toolInput": {"command": 7}}),
                      json.dumps({**shell, "toolInput": "ls"})):
            with self.subTest(stdin=stdin):
                result = run_adapter(stdin)
                self.assertEqual(result.returncode, 2)
                answer = json.loads(result.stdout)
                self.assertEqual(answer["decision"], "deny")
                self.assertTrue(answer["reason"].startswith("Blocked by repository policy: "),
                                answer["reason"])

    def test_a_broken_project_policy_exits_2(self):
        # A copy of the policy directory with a broken project_policy.py (template ADR 0009).
        with tempfile.TemporaryDirectory() as tmp:
            copy = Path(tmp) / "policy"
            copy.mkdir()
            for name in ("policy.py", "adapter_grok.py"):
                (copy / name).write_text((POLICY_DIR / name).read_text())
            (copy / "project_policy.py").write_text("this is not python\n")
            result = subprocess.run([sys.executable, str(copy / "adapter_grok.py")],
                                    input=grok_payload("git status", workspace=Path(tmp)),
                                    capture_output=True, text=True, timeout=60, check=False)
            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
            self.assertEqual(json.loads(result.stdout)["decision"], "deny")


class GrokWireShapeTest(unittest.TestCase):
    """#1121: the payload Grok Build sends. The Grok user guide (`grok 2.0.15 (public 1.0.106)`,
    shipped as `~/.grok/docs/user-guide/10-hooks.md`, Writing Hook Scripts, Input; read again
    2026-12-13: the example is the one recorded from Grok 1.0.104) gives this example of a
    PreToolUse event and says "The `hook_event_name` (snake_case key) carries Claude's PascalCase
    value; `hookEventName` (camelCase key) carries grok's snake_case value". Before #1121 the
    adapter matched only `hookEventName: "PreToolUse"` and let every real call through.

    The guide prints the example "reformatted here for readability; the payload also always
    includes `toolUseId` and `toolInputTruncated`": ALWAYS_INCLUDED adds those two, with the
    value of an input sent whole, so the payloads here are the ones a real call sends (#1219).
    The example as printed, without them, is denied: GrokTruncatedInputTest."""

    # The two fields the guide says every payload also carries; `false`: the input is whole.
    ALWAYS_INCLUDED = {"toolUseId": "call-0", "toolInputTruncated": False}
    # Verbatim from the guide, Writing Hook Scripts, Input.
    GUIDE_EXAMPLE = """\
{
  "hookEventName": "pre_tool_use",
  "hook_event_name": "PreToolUse",
  "sessionId": "abc-123",
  "cwd": "/Users/you/project",
  "workspaceRoot": "/Users/you/project",
  "permissionMode": "default",
  "toolName": "run_terminal_command",
  "toolInput": { "command": "npm test" },
  "timestamp": "2026-04-14T12:00:00Z"
}
"""

    def payload(self, command, event="pre_tool_use", alias="PreToolUse"):
        """The guide's example with this repository as the workspace and `command` to judge."""
        payload = {**json.loads(self.GUIDE_EXAMPLE), **self.ALWAYS_INCLUDED}
        payload.update(cwd=str(REPO_ROOT), workspaceRoot=str(REPO_ROOT), hookEventName=event,
                       toolInput={"command": command})
        if alias is None:
            del payload["hook_event_name"]
        else:
            payload["hook_event_name"] = alias
        return json.dumps(payload)

    def test_the_guides_example_payload_is_judged(self):
        import adapter_grok
        example = {**json.loads(self.GUIDE_EXAMPLE), **self.ALWAYS_INCLUDED}
        with mock.patch.object(policy, "evaluate_in_time",
                               wraps=policy.evaluate_in_time) as evaluate:
            result = run_adapter(json.dumps(example))
        self.assertEqual((result.returncode, result.stdout), (0, ""), result.stderr)
        self.assertEqual(evaluate.call_args.args[0], "npm test")
        self.assertEqual(adapter_grok.shell_command(example), "npm test")

    def test_a_denied_command_in_the_real_payload_exits_2(self):
        # AC1: `git add -A` is directory-level staging, which the policy denies.
        result = run_adapter(self.payload("git add -A"))
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        answer = json.loads(result.stdout)
        self.assertEqual(answer["decision"], "deny")
        self.assertIn("Blocked by repository policy", answer["reason"])
        self.assertIn("Directory-level staging", answer["reason"])

    def test_a_gate_in_the_real_payload_is_blocked(self):
        result = run_adapter(self.payload("gh pr merge 3"))
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        answer = json.loads(result.stdout)
        self.assertEqual(answer["decision"], "ask")
        self.assertIn("run it yourself", answer["reason"])

    def test_the_pascal_case_event_of_older_builds_is_judged_the_same_way(self):
        # AC2: older Grok builds sent `hookEventName: "PreToolUse"`, with or without the alias.
        for alias in ("PreToolUse", None):
            with self.subTest(alias=alias):
                result = run_adapter(self.payload("git add -A", event="PreToolUse", alias=alias))
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertIn("Directory-level staging", json.loads(result.stdout)["reason"])

    def test_the_claude_alias_alone_is_judged(self):
        # A payload whose camelCase event is not a PreToolUse one but whose Claude alias is
        # PreToolUse is judged rather than let through: the stricter reading of the two keys.
        result = run_adapter(self.payload("git add -A", event="", alias="PreToolUse"))
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)

    def test_any_other_event_gets_no_opinion(self):
        for event, alias in (("post_tool_use", "PostToolUse"), ("stop", "Stop"),
                             ("subagent_stop", "SubagentStop"), ("session_start", "SessionStart"),
                             ("user_prompt_submit", "UserPromptSubmit"),
                             ("PostToolUse", None), ("Stop", None)):
            with self.subTest(event=event):
                result = run_adapter(self.payload("git add -A", event=event, alias=alias))
                self.assertEqual((result.returncode, result.stdout), (0, ""), result.stderr)


class SharedTemporaryReaderTest(unittest.TestCase):
    """#1121 AC3: a Reviewer writes its verdict with `mktemp /tmp/review-<n>-XXXXXX`, outside
    the worktree (agent-delivery Section 3 step 2). The Grok adapter reads such a body file
    through one helper, hook_io.read_temporary_file (same rules as policy._temporary_path,
    #1385); a symlink out of the temporary directory or the workspace is still not read."""

    def setUp(self):
        import adapter_grok
        self.adapters = {"grok": adapter_grok}
        if any(str(REPO_ROOT.resolve()).startswith(root.rstrip("/"))
               for root in policy._TEMPORARY_DIRECTORIES):
            self.skipTest("the checkout lies in a temporary directory")
        self.tmp = Path(tempfile.mkdtemp(prefix="review-1121-", dir="/tmp"))
        self.addCleanup(shutil.rmtree, self.tmp)
        self.workspace = self.tmp / "workspace"
        self.workspace.mkdir()
        self.body = self.tmp / "review-3-k3Jq8Z"
        self.body.write_text("a note\n", encoding="utf-8")
        # Out of both the temporary directory and the workspace: a file of this checkout.
        (self.tmp / "out.md").symlink_to(REPO_ROOT / "README.md")
        (self.workspace / "in.md").symlink_to(self.body)

    def reader(self, name):
        return self.adapters[name].file_reader(str(self.workspace), str(self.workspace))

    def test_the_adapter_reads_through_the_shared_temporary_reader(self):
        import adapter_grok
        import hook_io
        self.assertIs(adapter_grok.read_temporary_file, hook_io.read_temporary_file)

    def test_a_literal_path_under_a_temporary_directory_is_read(self):
        for name in self.adapters:
            with self.subTest(adapter=name):
                self.assertEqual(self.reader(name)(str(self.body)), "a note\n")

    def test_a_symlink_out_of_the_temporary_directory_or_workspace_is_not_read(self):
        for name in self.adapters:
            for path in (str(self.tmp / "out.md"), "in.md",
                         f"{self.workspace}/../{self.body.name}", "/tmp"):
                with self.subTest(adapter=name, path=path):
                    self.assertIsNone(self.reader(name)(path))

    def test_a_verdict_body_in_tmp_is_read_under_grok(self):
        # The body is read, so the post meets the policy's verdict deny, not "cannot be read".
        self.body.write_text("REVIEW-VERDICT: APPROVE\nREVIEWED-HEAD: abc1234\n")
        result = run_adapter(grok_payload(f"gh pr comment 3 --body-file {self.body}"))
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        reason = json.loads(result.stdout)["reason"]
        self.assertIn("merges the PR by hand", reason)
        self.assertNotIn("cannot be read", reason)

    def test_a_plain_body_in_tmp_gets_no_opinion_under_grok(self):
        result = run_adapter(grok_payload(f"gh pr comment 3 --body-file {self.body}",
                                          workspace=self.workspace))
        self.assertEqual((result.returncode, result.stdout), (0, ""), result.stderr)
        # out.md leads out of the temporary directory into a checkout that is not the workspace.
        result = run_adapter(grok_payload(f"gh pr comment 3 --body-file {self.tmp}/out.md",
                                          workspace=self.workspace))
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("cannot be read", json.loads(result.stdout)["reason"])


class GrokVerdictTest(unittest.TestCase):
    """The Grok main session posts no REVIEW-VERDICT line while verdict provenance is on (#610):
    its payload carries no `subagentType`, so the post is denied with the supported unblock
    paths, and nothing is recorded (template ADRs 0014 and 0059). A review subagent's post:
    GrokReviewerVerdictTest (#1126)."""

    VERDICT = 'gh pr comment 3 --body "REVIEW-VERDICT: APPROVE\nREVIEWED-HEAD: abc1234"'

    def answer(self, stdin, config=None):
        import adapter_grok
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(policy, "load_config",
                               return_value=config if config is not None else
                               policy.load_config()), \
                mock.patch("sys.stdin", io.StringIO(stdin)), \
                mock.patch("sys.stdout", out), mock.patch("sys.stderr", err):
            code = adapter_grok.main()
        return code, out.getvalue()

    def test_a_verdict_post_is_denied_with_the_supported_unblock_paths(self):
        code, out = self.answer(grok_payload(self.VERDICT))
        self.assertEqual(code, 2)
        reason = json.loads(out)["reason"]
        # Per template ADR 0063 decision 1 (#807): the removed MAINTAINER-VERDICT is not named.
        for text in ("REVIEW-VERDICT", "Grok Build", "Claude Code", "merges the PR by hand",
                     "template ADRs 0059 and 0063"):
            self.assertIn(text, reason)
        self.assertNotIn("MAINTAINER-VERDICT", reason)

    def test_other_denies_carry_no_verdict_note(self):
        code, out = self.answer(grok_payload("docker compose down"))
        self.assertEqual(code, 2)
        self.assertNotIn("merges the PR by hand", json.loads(out)["reason"])

    def test_without_provenance_a_verdict_post_gets_no_opinion(self):
        self.assertEqual(self.answer(grok_payload(self.VERDICT),
                                     config={"verdict_provenance": False}), (0, ""))

    def test_a_verdict_post_is_never_recorded(self):
        with tempfile.TemporaryDirectory() as tmp:
            subprocess.run(["git", "init", "-q", tmp], check=True)
            for config in ({}, {"verdict_provenance": False}):
                with self.subTest(config=config):
                    self.answer(grok_payload(self.VERDICT, workspace=Path(tmp)), config=config)
                    self.assertFalse(Path(tmp, ".git", policy.VERDICT_RECORD).exists())


def load_agent_merge():
    """scripts/agent_merge.py as a module: the merge helper that trusts the verdict record."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("agent_merge_1126",
                                                  REPO_ROOT / "scripts" / "agent_merge.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class GrokReviewerVerdictTest(unittest.TestCase):
    """#1126: a Grok subagent whose `subagentType` is in `review_agents` posts a REVIEW-VERDICT,
    and the hook records it through verdict_recorder.record_verdicts, the recorder the Claude
    adapter uses too (template ADR 0014). The guide (Hooks, Porting Claude Code stop
    hooks): "Subagent identity is `subagentType`, not `agent_type`: grok puts it in the payload
    of the events that can fire inside a subagent"; it is absent in the main session."""

    HEAD = "abc1234def56"
    VERDICT = f"Findings: none.\n\nREVIEW-VERDICT: APPROVE\nREVIEWED-HEAD: {HEAD}\n"
    POST = "gh pr comment 3 --body-file verdict.md"

    def checkout(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        subprocess.run(["git", "init", "-q", str(tmp)], check=True)
        (tmp / "verdict.md").write_text(self.VERDICT)
        return tmp

    def record_path(self, checkout):
        return checkout / ".git" / policy.VERDICT_RECORD

    def records(self, checkout):
        path = self.record_path(checkout)
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def post(self, checkout, in_process=True, **fields):
        """The verdict post as Grok sends it, with each of `fields` set on the payload."""
        payload = json.loads(grok_payload(self.POST, workspace=checkout))
        payload.update(fields)
        return run_adapter(json.dumps(payload), cwd=checkout, in_process=in_process)

    def test_a_review_agent_posts_and_its_verdict_is_recorded(self):
        for in_process in (True, False):
            with self.subTest(in_process=in_process):
                tmp = self.checkout()
                result = self.post(tmp, in_process=in_process, subagentType="reviewer")
                self.assertEqual((result.returncode, result.stdout), (0, ""), result.stderr)
                [record] = self.records(tmp)
                self.assertEqual((record["verdict"], record["head"], record["agent_type"],
                                  record["runtime"]),
                                 ("APPROVE", self.HEAD, "reviewer", "grok"))

    def test_the_merge_helper_accepts_the_recorded_verdict_and_refuses_an_unrecorded_one(self):
        agent_merge = load_agent_merge()
        config = {"verdict_provenance": True}
        pr = {"comments": [{"createdAt": "2026-12-08T00:00:00Z", "body": self.VERDICT}],
              "reviews": []}
        tmp = self.checkout()
        with self.assertRaises(agent_merge.Refused):
            agent_merge.check_review(pr, self.HEAD, config, self.record_path(tmp))
        self.assertEqual(self.post(tmp, subagentType="reviewer").returncode, 0)
        self.assertIn("approved at",
                      agent_merge.check_review(pr, self.HEAD, config, self.record_path(tmp)))

    def denied_unrecorded(self, result, checkout, because="REVIEW-VERDICT"):
        """The post is denied as the main session's or a non-review agent's, and nothing is
        recorded."""
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        answer = json.loads(result.stdout)
        self.assertEqual(answer["decision"], "deny")
        self.assertIn(because, answer["reason"])
        self.assertEqual(self.records(checkout), [])
        return answer["reason"]

    def test_a_post_without_subagent_type_is_the_main_sessions_and_is_denied(self):
        # #1126 AC2: "Absent in the main session" (user guide, Hooks); null or empty counts too.
        for fields in ({}, {"subagentType": None}, {"subagentType": ""}):
            with self.subTest(fields=fields):
                tmp = self.checkout()
                reason = self.denied_unrecorded(self.post(tmp, **fields), tmp)
                self.assertIn("merges the PR by hand", reason)

    def test_a_type_outside_the_review_agents_is_denied(self):
        for agent in ("implementer", "integrator", "Reviewer", "reviewer ", "general-purpose"):
            with self.subTest(agent=agent):
                tmp = self.checkout()
                self.denied_unrecorded(self.post(tmp, subagentType=agent), tmp)

    def test_only_the_camel_case_key_names_the_agent(self):
        # "Subagent identity is `subagentType`, not `agent_type`": no snake_case spelling is
        # read, so an alias that disagrees with `subagentType`, or stands alone, names no one.
        for fields in ({"subagent_type": "reviewer"}, {"agent_type": "reviewer"},
                       {"subagentType": "implementer", "subagent_type": "reviewer"},
                       {"subagentType": "implementer", "agent_type": "reviewer"}):
            with self.subTest(fields=fields):
                tmp = self.checkout()
                self.denied_unrecorded(self.post(tmp, **fields), tmp)

    def test_an_agent_role_in_the_environment_or_the_command_names_no_reviewer(self):
        # The command text is the agent's own and binds no role; launch markers in the
        # environment bind one only through a launch record (#1385, test_grok_role_binding.py),
        # and without one the post is denied, naming the failed binding, and nothing recorded.
        env = {**os.environ, "AGENT_ROLE": "reviewer", "AGENT_LAUNCH_ID": "launch-0"}
        for in_process in (True, False):
            with self.subTest(in_process=in_process):
                tmp = self.checkout()
                payload = grok_payload(self.POST, workspace=tmp)
                result = run_adapter(payload, cwd=tmp, env=env, in_process=in_process)
                self.denied_unrecorded(result, tmp, because="launched role cannot be bound")
        tmp = self.checkout()
        payload = grok_payload(f"AGENT_ROLE=reviewer {self.POST}", workspace=tmp)
        self.denied_unrecorded(run_adapter(payload, cwd=tmp), tmp, because="AGENT_ROLE")

    def test_a_subagent_type_that_is_no_string_fails_closed(self):
        for value in (["reviewer"], {"name": "reviewer"}, 1, True):
            with self.subTest(value=value):
                tmp = self.checkout()
                result = self.post(tmp, subagentType=value)
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertIn("failing closed", json.loads(result.stdout)["reason"])
                self.assertEqual(self.records(tmp), [])

    def test_a_review_agent_is_held_to_the_read_only_allowlist(self):
        # The type is the policy's agent, so `read_only_agents` holds for a Grok subagent.
        tmp = self.checkout()
        payload = json.loads(grok_payload("git push origin HEAD", workspace=tmp))
        payload["subagentType"] = "reviewer"
        result = run_adapter(json.dumps(payload), cwd=tmp)
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertEqual(json.loads(result.stdout)["decision"], "deny")

    def test_a_missing_recorder_or_an_unwritable_record_denies_the_post(self):
        import adapter_grok
        for patch in (mock.patch.object(adapter_grok, "record_verdicts", None),
                      mock.patch.object(adapter_grok, "record_verdicts",
                                        side_effect=RuntimeError("record cannot be written"))):
            with self.subTest(patch=patch), patch:
                tmp = self.checkout()
                payload = json.loads(grok_payload(self.POST, workspace=tmp))
                payload["subagentType"] = "reviewer"
                out = io.StringIO()
                with mock.patch("sys.stdout", out), mock.patch("sys.stderr", io.StringIO()):
                    self.assertEqual(adapter_grok.respond(payload), 2)
                answer = json.loads(out.getvalue())
                self.assertEqual(answer["decision"], "deny")
                self.assertIn("failing closed", answer["reason"])
                self.assertEqual(self.records(tmp), [])


class GrokPolicyImportTest(unittest.TestCase):
    """Grok Build lets a crash through: a policy that cannot be imported must still deny."""

    def run_copy(self, policy_source):
        """Run a copy of the adapter whose directory holds `policy_source` as policy.py."""
        with tempfile.TemporaryDirectory() as tmp:
            copy = Path(tmp) / "policy"
            copy.mkdir()
            (copy / "adapter_grok.py").write_text((POLICY_DIR / "adapter_grok.py").read_text())
            if policy_source is not None:
                (copy / "policy.py").write_text(policy_source)
            return subprocess.run([sys.executable, str(copy / "adapter_grok.py")],
                                  input=grok_payload("git status", workspace=Path(tmp)),
                                  capture_output=True, text=True, cwd=tmp, timeout=60,
                                  check=False)

    def assert_denied(self, result):
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        answer = json.loads(result.stdout)
        self.assertEqual(set(answer), {"decision", "reason"})
        self.assertEqual(answer["decision"], "deny")
        self.assertIn("failing closed", result.stderr)

    def test_a_missing_policy_exits_2_with_a_json_deny(self):
        self.assert_denied(self.run_copy(None))

    def test_a_policy_that_fails_on_import_exits_2_with_a_json_deny(self):
        for source in ("raise RuntimeError('broken policy')\n", "def (:\n",
                       "import sys\nsys.exit(1)\n"):
            with self.subTest(source=source):
                self.assert_denied(self.run_copy(source))


class ClaudeAdapterUnderGrokTest(unittest.TestCase):
    """Why the Grok adapter ships: Grok Build reads `.claude/settings.json` hooks too."""

    def test_the_claude_adapter_gives_no_opinion_on_a_grok_payload(self):
        # adapter_claude.py reads the `tool_name` alias, which Grok Build sets to its own name
        # `run_terminal_command`, not `Bash`: it answers exit 0 with no output, which Grok
        # Build takes as allow. Only the Grok hook judges the call.
        result = run_adapter(grok_payload("docker compose down"), script="adapter_claude.py")
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))


class GrokEvaluationBudgetTest(unittest.TestCase):
    def setUp(self):
        import adapter_grok
        self.adapter = adapter_grok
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
        # Grok Build lets a call through on the hook's timeout: answer before it.
        def slow(*args, **kwargs):
            time.sleep(2)
            return policy.Decision("allow")
        policy.evaluate, policy.EVALUATION_BUDGET = slow, 0.2
        start = time.monotonic()
        code, out, _ = self.run_main(grok_payload("git status"))
        self.assertEqual((code, json.loads(out)["decision"]), (2, "deny"))
        self.assertIn("too complex for the policy to judge in time", json.loads(out)["reason"])
        self.assertLess(time.monotonic() - start, 1.5)

    def test_an_error_in_the_evaluation_exits_2(self):
        def broken(*args, **kwargs):
            raise RecursionError("deep")
        policy.evaluate = broken
        code, out, err = self.run_main(grok_payload("git status"))
        self.assertEqual((code, json.loads(out)["decision"]), (2, "deny"))
        self.assertIn("failing closed", err)


class GrokRecordsTest(unittest.TestCase):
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
            self.fail("adapter_grok.py did not answer within 5 s")

    def test_a_deny_and_an_ask_are_recorded_with_the_policy_action(self):
        run_adapter(grok_payload("docker compose down"))
        run_adapter(grok_payload("gh pr merge 3"))
        run_adapter(grok_payload("git status"))
        records = self.records()
        self.assertEqual([(r["record"], r["action"], r["runtime"], r["agent_type"], r["command"])
                          for r in records],
                         [("decision", "deny", "grok", None, "docker compose down"),
                          ("decision", "ask", "grok", None, "gh pr merge 3")])
        self.assertTrue(all(r["reason"] for r in records))

    def test_a_fifo_at_the_records_path_does_not_delay_the_answer(self):
        # A FIFO blocks a plain open() for writing until a reader comes; Grok Build lets the
        # call through on the hook's timeout, so a hanging record would turn a deny into allow.
        os.mkfifo(self.file)
        for command, action in (("docker compose down", "deny"), ("gh pr merge 3", "ask")):
            with self.subTest(command=command):
                result = self.bounded(grok_payload(command))
                self.assertEqual(result.returncode, 2)
                self.assertEqual(json.loads(result.stdout)["decision"], action)

    def test_a_record_error_of_any_kind_changes_no_decision(self):
        with mock.patch.object(session_records, "record_decision", side_effect=SystemExit(9)):
            result = run_adapter(grok_payload("gh pr merge 3"))
        self.assertEqual((result.returncode, json.loads(result.stdout)["decision"]), (2, "ask"))
        self.file.mkdir()  # open() fails on a directory
        result = run_adapter(grok_payload("docker compose down"), in_process=False)
        self.assertEqual((result.returncode, json.loads(result.stdout)["decision"]), (2, "deny"))

    def test_records_go_to_the_workspace_never_to_the_commands_cwd(self):
        project, other = Path(tempfile.mkdtemp()), Path(tempfile.mkdtemp())
        for path in (project, other):
            self.addCleanup(shutil.rmtree, path)
            subprocess.run(["git", "init", "-q", str(path)], check=True)
        env = {k: v for k, v in os.environ.items() if k != session_records.ENV_FILE}
        result = self.bounded(grok_payload("docker compose down", cwd=other, workspace=project),
                              cwd=project, env=env)
        self.assertEqual(json.loads(result.stdout)["decision"], "deny")
        self.assertTrue((project / session_records.RECORDS_FILE).is_file())
        self.assertFalse((other / ".agents").exists())


class GrokReviewScriptTest(unittest.TestCase):
    """#1162: the adapter passes the policy the `is_script` predicate the Claude adapter builds
    (adapter_claude.script_predicate, template ADR 0021), so a `review_commands` entry naming a
    repository script is judged the same way under both runtimes."""

    REVIEW_SCRIPT = "python3 scripts/rule_repeats.py"

    def setUp(self):
        config = dict(policy.load_config())
        config.update(read_only_agents=["reviewer"], review_commands=[self.REVIEW_SCRIPT])
        self.config = config
        patch = mock.patch.object(policy, "load_config", return_value=config)
        patch.start()
        self.addCleanup(patch.stop)

    def checkout(self, git=True):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        if git:
            subprocess.run(["git", "init", "-q", str(tmp)], check=True)
        return tmp

    def judged(self, checkout):
        """The adapter's answer on REVIEW_SCRIPT in `checkout` and the `is_script` it passed."""
        with mock.patch.object(policy, "evaluate_in_time",
                               wraps=policy.evaluate_in_time) as evaluate:
            result = run_adapter(grok_payload(self.REVIEW_SCRIPT, workspace=checkout,
                                              cwd=checkout), cwd=checkout)
        return result, evaluate.call_args.kwargs.get("is_script")

    def reviewer_action(self, is_script):
        return policy.evaluate(self.REVIEW_SCRIPT, self.config, agent="reviewer",
                               is_script=is_script).action

    def test_the_adapter_passes_the_claude_adapters_is_script(self):
        import adapter_claude
        checkout = self.checkout()
        (checkout / "scripts").mkdir()
        (checkout / "scripts" / "rule_repeats.py").write_text("print('ok')\n")
        result, is_script = self.judged(checkout)
        # The payload names no agent: the main session's answer is unchanged (no opinion).
        self.assertEqual((result.returncode, result.stdout), (0, ""), result.stderr)
        self.assertIsNotNone(is_script)
        self.assertTrue(is_script("scripts/rule_repeats.py"))
        claude = adapter_claude.script_predicate(str(checkout))
        self.assertEqual(self.reviewer_action(is_script), self.reviewer_action(claude))
        self.assertEqual(self.reviewer_action(is_script), "allow")

    def test_a_path_that_is_no_regular_file_of_the_checkout_is_no_script(self):
        outside = self.checkout(git=False)
        (outside / "rule_repeats.py").write_text("print('elsewhere')\n")

        def linked_file(checkout):
            (checkout / "scripts").mkdir()
            (checkout / "scripts" / "rule_repeats.py").symlink_to(outside / "rule_repeats.py")

        def no_checkout(checkout):
            shutil.rmtree(checkout / ".git")
            (checkout / "scripts").mkdir()
            (checkout / "scripts" / "rule_repeats.py").write_text("print('ok')\n")

        cases = {"missing": lambda checkout: (checkout / "scripts").mkdir(),
                 "linked file": linked_file,
                 "linked directory": lambda checkout: (checkout / "scripts").symlink_to(outside),
                 "directory": lambda checkout: (checkout / "scripts" / "rule_repeats.py").mkdir(
                     parents=True),
                 "no checkout": no_checkout}
        for name, build in cases.items():
            with self.subTest(case=name):
                checkout = self.checkout()
                build(checkout)
                result, is_script = self.judged(checkout)
                self.assertEqual((result.returncode, result.stdout), (0, ""), result.stderr)
                self.assertIsNotNone(is_script)
                self.assertFalse(is_script("scripts/rule_repeats.py"))
                self.assertEqual(self.reviewer_action(is_script), self.reviewer_action(None))


class GrokFileToolTest(unittest.TestCase):
    """#1213 AC2: a Grok file edit is judged by policy.evaluate_file_write (template ADR 0068)
    on its path as given and as its symlinks resolve, the stricter decision kept. The guide's
    Tool Name Aliases: "`StrReplace` and `Write` name the file in `path`" and "`EditNotebook`
    names the notebook in `target_notebook`"; Grok's own tools name it in `file_path`."""

    # (tool, the toolInput key that names the file)
    TOOLS = (("search_replace", "file_path"), ("hashline_edit", "file_path"),
             ("write", "file_path"), ("StrReplace", "path"), ("Write", "path"),
             ("EditNotebook", "target_notebook"))
    PROTECTED = (".claude/settings.json", ".claude/settings.local.json", ".git/config",
                 "sub/.GIT/hooks/pre-commit", ".agents/state/records.jsonl",
                 ".grok/hooks/policy.json", ".cursor/hooks.json", ".agents/hooks.json",
                 "docs/../.claude/settings.json")

    def answer(self, result):
        """(decision, reason) of a blocked call; (None, None) when the adapter said nothing."""
        if (result.returncode, result.stdout) == (0, ""):
            return None, None
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        answer = json.loads(result.stdout)
        self.assertEqual(set(answer), {"decision", "reason"})
        return answer["decision"], answer["reason"]

    def expected(self, path, agent=None, cwd=REPO_ROOT):
        """The answer the Grok contract gives for policy.evaluate_file_write's decision."""
        decision = policy.evaluate_file_write("search_replace", path, policy.load_config(),
                                              agent=agent, cwd=str(cwd))
        return {"allow": None, "ask": "ask", "deny": "deny"}[decision.action], decision

    def test_a_protected_target_in_each_path_key_is_blocked(self):
        # The main session's write to a protected target is the policy's ask, which blocks with
        # exit 2 (#1126 AC3).
        for tool, key in self.TOOLS:
            for path in self.PROTECTED:
                with self.subTest(tool=tool, path=path):
                    decision, reason = self.answer(run_file_tools(file_payload(tool,
                                                                               {key: path})))
                    self.assertEqual(decision, "ask")
                    self.assertIn("confirmation", reason)
                    self.assertIn(path, reason)

    def test_the_snake_case_alias_alone_is_read(self):
        for tool, key in self.TOOLS:
            with self.subTest(tool=tool):
                decision, reason = self.answer(run_file_tools(file_payload(
                    tool, {key: ".claude/settings.json"}, alias_only=True)))
                self.assertEqual(decision, "ask")
                self.assertIn("settings.json", reason)

    def test_the_main_session_gets_the_policys_ask_as_the_grok_ask_answer(self):
        # The main session's ask answers `{"decision": "ask"}` with exit 2, which blocks the
        # edit (FILE_ASK_REASON), and carries the policy's reason, as the shell gates do.
        for path in self.PROTECTED + ("README.md", "docs/notes.md"):
            with self.subTest(path=path):
                expected, policy_decision = self.expected(path)
                decision, reason = self.answer(run_file_tools(file_payload(
                    "search_replace", {"file_path": path})))
                self.assertEqual(decision, expected)
                if policy_decision.action == "ask":
                    self.assertIn(policy_decision.reason, reason)

    def test_a_subagent_is_denied_a_protected_target(self):
        for path in self.PROTECTED:
            with self.subTest(path=path):
                _, policy_decision = self.expected(path, agent="implementer")
                self.assertEqual(policy_decision.action, "deny")
                decision, reason = self.answer(run_file_tools(file_payload(
                    "search_replace", {"file_path": path}, subagent="implementer")))
                self.assertEqual(decision, "deny")
                self.assertEqual(reason, f"Blocked by repository policy: {policy_decision.reason}")
        self.assertEqual(self.answer(run_file_tools(file_payload(
            "search_replace", {"file_path": "README.md"}, subagent="implementer"))),
            (None, None))

    def test_a_read_only_subagent_may_write_nothing(self):
        decision, reason = self.answer(run_file_tools(file_payload(
            "write", {"file_path": "README.md"}, subagent="reviewer")))
        self.assertEqual(decision, "deny")
        self.assertIn("read-only", reason)

    def test_write_and_search_replace_are_decided_by_evaluate_file_write(self):
        # #1177 regression: the answer is whatever policy.evaluate_file_write decides, the
        # judge of the Claude Code file tools, asked with the tool, the path, and the agent.
        import adapter_grok
        answers = {"deny": ("deny", "Blocked by repository policy: a sentinel reason"),
                   "ask": ("ask", adapter_grok.FILE_ASK_REASON.format("a sentinel reason")),
                   "allow": (None, None)}
        for tool in ("write", "search_replace"):
            for action, expected in answers.items():
                with self.subTest(tool=tool, action=action), mock.patch.object(
                        policy, "evaluate_file_write",
                        return_value=policy.Decision(action, "a sentinel reason")) as judge:
                    result = run_file_tools(file_payload(tool, {"file_path": "docs/notes.md"},
                                                         subagent="implementer"))
                    self.assertEqual(self.answer(result), expected)
                    self.assertTrue(judge.call_args_list)
                    for call in judge.call_args_list:
                        self.assertEqual(call.args[0], tool)
                        self.assertEqual(call.kwargs["agent"], "implementer")
                        self.assertEqual(call.kwargs["cwd"], str(REPO_ROOT))
                    self.assertEqual(judge.call_args_list[0].args[1], "docs/notes.md")

    def checkouts(self):
        """A scratch main checkout (its `.git` is a directory) holding a linked worktree (its
        `.git` is a `gitdir:` file), each with a file under `.agents/policy/`: (main, worktree)."""
        tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, tmp)
        main = tmp / "repo"
        admin = main / ".git" / "worktrees" / "agent-x"
        admin.mkdir(parents=True)
        (admin / "commondir").write_text("../..\n")
        worktree = main / ".claude" / "worktrees" / "agent-x"
        worktree.mkdir(parents=True)
        (worktree / ".git").write_text(f"gitdir: {admin}\n")
        (admin / "gitdir").write_text(f"{worktree}/.git\n")
        for root in (main, worktree):
            (root / ".agents" / "policy").mkdir(parents=True)
            (root / ".agents" / "policy" / "policy.py").write_text("# scratch\n")
        return main, worktree

    def policy_writes(self, path, cwd, subagent=None):
        """Yields (the adapter's (decision, reason), the policy's own Decision) for a `write`
        and a `search_replace` of `path` by `subagent` (None: the main session) from `cwd`."""
        for tool in ("write", "search_replace"):
            result = run_file_tools(file_payload(tool, {"file_path": str(path)}, workspace=cwd,
                                                 cwd=cwd, subagent=subagent), cwd=cwd)
            yield self.answer(result), policy.evaluate_file_write(
                tool, str(path), policy.load_config(), agent=subagent, cwd=str(cwd))

    def test_a_subagent_is_denied_the_main_checkouts_policy_code(self):
        # #1177 regression (absorbs #1241): a call with `subagentType`, made from the
        # subagent's worktree, that names a file under the main checkout's `.agents/policy/`
        # by an absolute or a relative path is denied, as policy.evaluate_file_write decides.
        main, worktree = self.checkouts()
        for path in (main / ".agents" / "policy" / "policy.py",
                     "../../../.agents/policy/policy.py"):
            for answer, judged in self.policy_writes(path, worktree, subagent="implementer"):
                with self.subTest(path=str(path)):
                    self.assertEqual(judged.action, "deny")
                    self.assertEqual(answer, ("deny", "Blocked by repository policy: "
                                              f"{judged.reason}"))
                    self.assertIn("the policy code under .agents/policy/", judged.reason)

    def test_the_main_session_and_a_worktrees_own_policy_code_follow_the_policy(self):
        # #1177 regression (absorbs #1241): the same path from the main session (no
        # `subagentType`), and a path under the agent worktree's own `.agents/policy/`, get the
        # answer policy.evaluate_file_write gives, whatever it is; so does a call made from
        # the main checkout itself.
        import adapter_grok
        main, worktree = self.checkouts()
        in_main = main / ".agents" / "policy" / "policy.py"
        in_worktree = worktree / ".agents" / "policy" / "policy.py"
        for path, cwd, subagent in ((in_main, worktree, None), (in_main, main, None),
                                    (".agents/policy/policy.py", main, None),
                                    (in_main, main, "implementer"),
                                    (in_worktree, worktree, "implementer"),
                                    (".agents/policy/policy.py", worktree, "implementer"),
                                    (in_worktree, worktree, None)):
            for answer, judged in self.policy_writes(path, cwd, subagent=subagent):
                with self.subTest(path=str(path), cwd=cwd.name, subagent=subagent):
                    self.assertEqual(answer, {
                        "allow": (None, None),
                        "ask": ("ask", adapter_grok.FILE_ASK_REASON.format(judged.reason)),
                        "deny": ("deny", f"Blocked by repository policy: {judged.reason}"),
                    }[judged.action])
        # The policy tells the checkouts apart: the main session is asked before it writes the
        # main checkout's policy code from a worktree, and a worktree's own copy is free.
        self.assertEqual([judged.action for _, judged in self.policy_writes(in_main, worktree)],
                         ["ask", "ask"])
        self.assertEqual([judged.action for _, judged in
                          self.policy_writes(in_worktree, worktree, subagent="implementer")],
                         ["allow", "allow"])

    def test_a_symlink_to_a_protected_target_is_judged_where_it_resolves(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".claude").mkdir()
            (root / ".claude" / "settings.json").write_text("{}")
            (root / "notes.json").symlink_to(root / ".claude" / "settings.json")
            (root / "cfg").symlink_to(root / ".claude")
            for path in ("notes.json", "cfg/settings.json", str(root / "notes.json")):
                with self.subTest(path=path):
                    self.assertEqual(self.expected(path, cwd=root)[0], None)
                    decision, reason = self.answer(run_file_tools(
                        file_payload("StrReplace", {"path": path}, workspace=root),
                        cwd=root))
                    self.assertEqual(decision, "ask")
                    self.assertIn("settings.json", reason)

    def test_a_relative_path_resolves_against_the_events_cwd(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "sub").mkdir()
            (root / ".claude").mkdir()
            (root / "sub" / "link").symlink_to(root / ".claude")
            # Judged from the process's directory instead, the path would name nothing.
            decision, reason = self.answer(run_file_tools(
                file_payload("search_replace", {"file_path": "link/settings.json"},
                             workspace=root, cwd=root / "sub"), cwd=REPO_ROOT))
            self.assertEqual(decision, "ask")
            self.assertIn("settings.json", reason)

    def test_the_strictest_of_several_path_keys_decides(self):
        decision, reason = self.answer(run_file_tools(file_payload(
            "search_replace", {"file_path": "README.md", "path": ".git/config"},
            subagent="implementer")))
        self.assertEqual(decision, "deny")
        self.assertIn(".git", reason)

    def test_the_shell_entry_still_judges_only_commands(self):
        # The `Bash` entry runs the adapter without the argument and keeps its contract.
        result = run_adapter(file_payload("search_replace", {"file_path": "README.md"}))
        self.assertEqual(self.answer(result)[0], "deny")
        self.assertIn("no shell command", result.stdout)

    def test_a_file_tool_ask_is_recorded_with_the_tool_and_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            records = Path(tmp) / "records.jsonl"
            with mock.patch.dict(os.environ, {session_records.ENV_FILE: str(records)}):
                run_file_tools(file_payload("search_replace",
                                            {"file_path": ".claude/settings.json"}))
            lines = [json.loads(line) for line in records.read_text().splitlines()]
        self.assertEqual([(r["action"], r["runtime"], r["command"]) for r in lines],
                         [("ask", "grok", "search_replace .claude/settings.json")])

    def test_a_real_process_judges_a_file_edit(self):
        result = run_file_tools(file_payload("write", {"file_path": ".git/config"}),
                                in_process=False)
        self.assertEqual(self.answer(result)[0], "ask")
        result = run_file_tools(file_payload("write", {"file_path": "README.md"}),
                                in_process=False)
        self.assertEqual((result.returncode, result.stdout), (0, ""), result.stderr)


class GrokFileToolFailClosedTest(unittest.TestCase):
    """#1213 AC3: a file-tool call the adapter cannot judge is denied, and an ordinary path is
    allowed. The entry also sets `failClosed`, but the adapter answers a deny itself."""

    def denied(self, result):
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        answer = json.loads(result.stdout)
        self.assertEqual(answer["decision"], "deny")
        self.assertIn("failing closed", answer["reason"])
        return answer["reason"]

    def test_a_call_with_no_readable_path_is_denied(self):
        for tool_input in ({}, {"file_path": ""}, {"file_path": 3}, {"path": None},
                           {"target_notebook": ["a.ipynb"]}, {"command": "git status"},
                           {"file_path": "README.md", "path": 7}, "README.md", None):
            with self.subTest(tool_input=tool_input):
                reason = self.denied(run_file_tools(file_payload("search_replace", tool_input)))
                self.assertIn("file path", reason)

    def test_a_payload_that_cannot_be_parsed_is_denied(self):
        for stdin in ("{not json", "[]", '"search_replace"', "",
                      json.dumps({"hookEventName": "pre_tool_use",
                                  "toolInputTruncated": False})):
            with self.subTest(stdin=stdin):
                self.denied(run_file_tools(stdin))

    def test_a_policy_that_cannot_be_imported_denies(self):
        stdin = file_payload("search_replace", {"file_path": "README.md"})
        for source in (None, "raise RuntimeError('broken policy')\n", "import sys\nsys.exit(0)\n"):
            with self.subTest(source=source), tempfile.TemporaryDirectory() as tmp:
                copy = Path(tmp) / "policy"
                copy.mkdir()
                for name in ("adapter_grok.py", "adapter_claude.py"):
                    (copy / name).write_text((POLICY_DIR / name).read_text())
                if source is not None:
                    (copy / "policy.py").write_text(source)
                result = subprocess.run([sys.executable, str(copy / "adapter_grok.py"),
                                         "file-tools"], input=stdin, capture_output=True,
                                        text=True, cwd=tmp, timeout=60, check=False)
                self.assertIn("could not be imported", self.denied(result))

    def test_an_error_in_the_judge_denies(self):
        stdin = file_payload("search_replace", {"file_path": "README.md"})
        for error in (RuntimeError("judge"), SystemExit(0)):
            with self.subTest(error=error), mock.patch.object(policy, "evaluate_file_write",
                                                              side_effect=error):
                self.denied(run_file_tools(stdin))

    def test_an_unknown_action_denies(self):
        stdin = file_payload("search_replace", {"file_path": "README.md"})
        with mock.patch.object(policy, "evaluate_file_write",
                               return_value=policy.Decision("maybe")):
            self.assertIn("unknown action", self.denied(run_file_tools(stdin)))

    def test_an_ordinary_path_is_allowed(self):
        for tool, tool_input in (("search_replace", {"file_path": "README.md"}),
                                 ("write", {"file_path": "docs/new.md", "content": "x"}),
                                 ("StrReplace", {"path": "scripts/x.py"}),
                                 ("EditNotebook", {"target_notebook": "nb/a.ipynb"})):
            with self.subTest(tool=tool):
                result = run_file_tools(file_payload(tool, tool_input))
                self.assertEqual((result.returncode, result.stdout), (0, ""), result.stderr)

    def test_other_events_get_no_opinion(self):
        for event in ("post_tool_use", "stop", "subagent_stop"):
            with self.subTest(event=event):
                result = run_file_tools(file_payload("search_replace", {"file_path": ".git/x"},
                                                     event=event))
                self.assertEqual((result.returncode, result.stdout), (0, ""), result.stderr)


class GrokCommandToolTest(unittest.TestCase):
    """#1177 AC2 and AC3: the command entry's matcher names the shell tool and four more tools
    that run a command. Only the shell tool's payload is recorded (the guide's example in
    GrokWireShapeTest, #1121), so the adapter reads a command only from a call that every tool
    key names as the shell tool. Any other call is denied with exit 2 and a reason naming the
    tool: the adapter guesses no field name, even one that happens to be `command`. The deny is
    the policy's, worded and recorded like any other (#1405, GrokCommandEntryDenyTest)."""

    def judged(self, payload):
        """(result, the commands the shared policy was asked to judge) for `payload`."""
        with mock.patch.object(policy, "evaluate_in_time",
                               wraps=policy.evaluate_in_time) as evaluate:
            result = run_adapter(json.dumps(payload))
        return result, [call.args[0] for call in evaluate.call_args_list]

    def unread(self, payload, named):
        """The policy's deny of a call whose command is not read (#1405): exit 2, a JSON deny
        whose reason is a repository-policy deny holding `named`, and no call of the shared
        policy's command judge."""
        result, commands = self.judged(payload)
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        answer = json.loads(result.stdout)
        self.assertEqual(set(answer), {"decision", "reason"})
        self.assertEqual(answer["decision"], "deny")
        self.assertTrue(answer["reason"].startswith("Blocked by repository policy: "),
                        answer["reason"])
        self.assertIn(named, answer["reason"])
        self.assertEqual(commands, [])
        return answer["reason"]

    def unrecorded(self, tool):
        """The recorded shell payload with `toolName` and its alias changed to `tool`: denied
        whatever its `command` holds, a command the policy allows included."""
        for command in ("git status", "docker compose down"):
            with self.subTest(tool=tool, command=command):
                reason = self.unread(json.loads(grok_payload(command, tool=tool)), repr(tool))
                self.assertIn("no shell command", reason)
                self.assertNotIn("failing closed", reason)

    def test_bash_selects_the_shell_tool_whose_recorded_command_the_policy_judges(self):
        """The matcher name `Bash` selects `run_terminal_command` (Tool Name Aliases), the one
        tool with a recorded live payload: its `toolInput.command` goes to the shared policy."""
        result, commands = self.judged(json.loads(grok_payload("git status")))
        self.assertEqual((result.returncode, result.stdout), (0, ""), result.stderr)
        self.assertEqual(commands, ["git status"])
        result, commands = self.judged(json.loads(grok_payload("docker compose down")))
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("Blocked by repository policy", json.loads(result.stdout)["reason"])
        self.assertEqual(commands, ["docker compose down"])

    def test_monitor_has_no_recorded_payload_and_is_denied(self):
        """No live payload shape is recorded for `monitor`: this test is built on the recorded
        shell payload with the tool name changed, and the call is denied."""
        self.unrecorded("monitor")

    def test_workflow_has_no_recorded_payload_and_is_denied(self):
        """No live payload shape is recorded for `workflow`: this test is built on the recorded
        shell payload with the tool name changed, and the call is denied."""
        self.unrecorded("workflow")

    def test_scheduler_create_has_no_recorded_payload_and_is_denied(self):
        """No live payload shape is recorded for `scheduler_create`: this test is built on the
        recorded shell payload with the tool name changed, and the call is denied."""
        self.unrecorded("scheduler_create")

    def test_kill_command_or_subagent_has_no_recorded_payload_and_is_denied(self):
        """No live payload shape is recorded for `kill_command_or_subagent`: this test is built
        on the recorded shell payload with the tool name changed, and the call is denied."""
        self.unrecorded("kill_command_or_subagent")

    def test_each_tool_the_matcher_names_has_a_test_of_its_own(self):
        # AC3: one test per tool, named `test_<tool>_...`, so a tool added to the matcher
        # without a test fails here.
        for tool in COMMAND_MATCHER_TOOLS:
            with self.subTest(tool=tool):
                self.assertEqual(len([name for name in dir(self)
                                      if name.startswith(f"test_{tool.lower()}_")]), 1)

    def test_any_other_tool_is_denied_though_it_carries_a_command(self):
        # The matcher is the project's: a tool it catches that is not the recorded shell tool
        # is denied, never judged on a field the adapter only assumes.
        for tool in ("read_file", "spawn_subagent", "Task", "run_terminal_command_2", "BASH",
                     "", " run_terminal_command"):
            with self.subTest(tool=tool):
                self.unread(json.loads(grok_payload("git status", tool=tool)), repr(tool))

    def test_both_tool_keys_must_name_the_shell_tool(self):
        # `toolName` and its snake_case alias `tool_name`: one that names another tool, or
        # holds no string, denies the call, and so does a call that names no tool at all.
        shell = json.loads(grok_payload("git status"))
        for key, other in (("toolName", "tool_name"), ("tool_name", "toolName")):
            with self.subTest(key=key):
                self.unread({**shell, key: "monitor"}, "'monitor'")
                self.unread({**shell, key: 7}, "7")
                self.unread({**shell, key: None}, "None")
                alone = {name: value for name, value in shell.items() if name != other}
                result, commands = self.judged(alone)
                self.assertEqual((result.returncode, result.stdout), (0, ""), result.stderr)
                self.assertEqual(commands, ["git status"])
        nameless = {name: value for name, value in shell.items()
                    if name not in ("toolName", "tool_name")}
        self.unread(nameless, "names no tool")

    def test_a_shell_call_without_a_readable_command_names_the_tool(self):
        for tool_input in ({}, {"cmd": "git status"}, {"command": 7}, {"command": None},
                           {"command": ["git", "status"]}, "git status", None):
            with self.subTest(tool_input=tool_input):
                payload = json.loads(grok_payload("", tool_input=tool_input))
                payload["toolInput"] = payload["tool_input"] = tool_input
                self.unread(payload, "'run_terminal_command'")

    def test_a_shell_call_carrying_only_the_tool_input_alias_is_judged(self):
        # #1379 AC4. The user guide (Hooks, Porting Claude Code hooks): "grok's stdin envelope
        # uses camelCase keys, and also sends Claude's snake_case spelling of these top-level
        # keys: ... `tool_name`, `tool_input`": the alias alone carries the command.
        for command, status in (("git status", 0), ("docker compose down", 2)):
            with self.subTest(command=command):
                payload = json.loads(grok_payload(command))
                del payload["toolInput"]
                result, commands = self.judged(payload)
                self.assertEqual(result.returncode, status, result.stdout + result.stderr)
                self.assertEqual(commands, [command])

    def test_a_shell_call_without_any_tool_input_names_the_tool(self):
        payload = json.loads(grok_payload("git status"))
        del payload["toolInput"], payload["tool_input"]
        self.unread(payload, "'run_terminal_command'")

    def test_a_shell_call_whose_input_and_alias_disagree_names_the_tool(self):
        # Either key could be the one Grok Build acts on, so neither command is judged alone.
        for alias in ({"command": "docker compose down"}, {"cmd": "git status"}, "git status"):
            with self.subTest(alias=alias):
                payload = json.loads(grok_payload("git status"))
                payload["tool_input"] = alias
                self.unread(payload, "'run_terminal_command'")

    def test_each_recorded_name_of_the_shell_tool_is_judged(self):
        # `run_terminal_command`, the matcher alias `Bash`, and the preset alias `Shell`
        # (user guide, Hooks, Tool Name Aliases).
        for tool in ("run_terminal_command", "Bash", "Shell"):
            with self.subTest(tool=tool):
                result, commands = self.judged(json.loads(grok_payload("gh pr merge 3",
                                                                       tool=tool)))
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertEqual(json.loads(result.stdout)["decision"], "ask")
                self.assertEqual(commands, ["gh pr merge 3"])

    def test_the_bash_name_is_not_a_shell_tool(self):
        # Only the removed Cursor adapter forwarded a shell call named `bash` (#1390): no
        # recorded Grok payload names it, so it is denied like any other unrecorded tool.
        result = run_adapter(grok_payload("git status", tool="bash"))
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertEqual(json.loads(result.stdout)["decision"], "deny")
        self.assertIn("'bash'", json.loads(result.stdout)["reason"])


class GrokCommandEntryDenyTest(unittest.TestCase):
    """#1405: on the command entry, a call of a tool that is not the shell tool, and a shell
    call whose command cannot be read, are policy denies: the reason starts with `Blocked by
    repository policy:` and names the tool or why, and the deny is appended to the agent records
    with runtime `grok`, as the file-tool entry's `CallDynamicTool` deny is (#1384). The records
    go to a scratch file, never to the checkout's own."""

    PREFIX = "Blocked by repository policy: "

    def setUp(self):
        import adapter_grok
        self.adapter = adapter_grok
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        self.file = tmp / "records.jsonl"
        patcher = mock.patch.dict(os.environ, {session_records.ENV_FILE: str(self.file)})
        patcher.start()
        self.addCleanup(patcher.stop)

    def answer(self, payload):
        """(status, stdout, stderr, records) of the command entry for `payload`, with the
        records file emptied first; the shared policy's command judge is never called."""
        self.file.unlink(missing_ok=True)
        out, err = io.StringIO(), io.StringIO()
        with mock.patch("sys.stdout", out), mock.patch("sys.stderr", err), \
                mock.patch.object(policy, "evaluate_in_time",
                                  wraps=policy.evaluate_in_time) as evaluate:
            status = self.adapter.respond(payload)
        self.assertEqual(evaluate.call_args_list, [])
        records = ([json.loads(line) for line in self.file.read_text().splitlines()]
                   if self.file.exists() else [])
        return status, out.getvalue(), err.getvalue(), records

    def policy_deny(self, payload, named, subagent=None):
        """(reason, record) of the policy's deny of `payload`: exit 2, a JSON deny whose reason
        starts with PREFIX and holds `named`, and exactly one deny recorded with runtime `grok`
        and that reason."""
        status, out, err, records = self.answer(payload)
        self.assertEqual(status, 2, out + err)
        answer = json.loads(out)
        self.assertEqual(set(answer), {"decision", "reason"})
        self.assertEqual(answer["decision"], "deny")
        reason = answer["reason"]
        self.assertTrue(reason.startswith(self.PREFIX), reason)
        self.assertIn(named, reason)
        self.assertEqual([(r["record"], r["action"], r["runtime"], r.get("agent_type"))
                          for r in records], [("decision", "deny", "grok", subagent)])
        self.assertEqual(records[0]["reason"], reason.removeprefix(self.PREFIX))
        return reason, records[0]

    def test_a_tool_that_is_not_the_shell_tool_is_a_recorded_policy_deny(self):
        # AC1: the matcher's other tools, any tool it may catch, and the dynamic tool, for the
        # main session and a subagent; the record names the tool as its command.
        for tool in COMMAND_MATCHER_TOOLS[1:] + ("read_file", "CallDynamicTool", "bash", ""):
            for subagent in (None, "implementer"):
                with self.subTest(tool=tool, subagent=subagent):
                    payload = json.loads(grok_payload("git status", tool=tool))
                    if subagent is not None:
                        payload["subagentType"] = subagent
                    reason, record = self.policy_deny(payload, repr(tool), subagent)
                    self.assertIn("no live payload shape is recorded", reason)
                    self.assertEqual(record["command"], tool)
        # A tool key that names no string, and a call that names no tool at all.
        shell = json.loads(grok_payload("git status"))
        for key in ("toolName", "tool_name"):
            for value in (7, None, "monitor"):
                with self.subTest(key=key, value=value):
                    self.policy_deny({**shell, key: value}, repr(value))
        nameless = {name: value for name, value in shell.items()
                    if name not in ("toolName", "tool_name")}
        self.policy_deny(nameless, "names no tool")

    def test_a_shell_call_whose_command_cannot_be_read_is_a_recorded_policy_deny(self):
        # AC2: a missing command, one that is no string, an input that is no object, no input
        # at all, and an input and alias that disagree: each reason says why.
        def shell(tool_input, alias):
            payload = json.loads(grok_payload("git status"))
            payload["toolInput"], payload["tool_input"] = tool_input, alias
            return payload
        missing = json.loads(grok_payload("git status"))
        del missing["toolInput"], missing["tool_input"]
        cases = [(shell({}, {}), "no shell command in toolInput"),
                 (shell({"cmd": "git status"}, {"cmd": "git status"}), "keys: ['cmd']"),
                 (shell({"command": 7}, {"command": 7}), "must be a string"),
                 (shell({"command": None}, {"command": None}), "must be a string"),
                 (shell("git status", "git status"), "must be an object"),
                 (shell(None, None), "must be an object"),
                 (missing, "carries no toolInput or tool_input"),
                 (shell({"command": "git status"}, {"command": "docker compose down"}),
                  "name different commands")]
        for payload, why in cases:
            for subagent in (None, "implementer"):
                with self.subTest(why=why, subagent=subagent):
                    if subagent is not None:
                        payload = dict(payload, subagentType=subagent)
                    reason, record = self.policy_deny(payload, why, subagent)
                    self.assertIn("'run_terminal_command'", reason)
                    self.assertEqual(record["command"], "run_terminal_command")

    def test_an_internal_error_still_fails_closed_after_the_truncation_and_event_checks(self):
        # AC3: a policy that cannot be imported, or a config that cannot be loaded, is an
        # adapter error, answered through fail() and never recorded, also for a call the
        # policy would deny; a cut input and another event are decided before any of it.
        other_tool = json.loads(grok_payload("git status", tool="monitor"))
        unreadable = json.loads(grok_payload("git status"))
        unreadable["toolInput"] = unreadable["tool_input"] = {"cmd": "git status"}
        errors = (("POLICY_ERROR", ImportError("the policy is gone"), "the policy is gone"),
                  ("load_config", RuntimeError("the config is broken"), "the config is broken"))
        for name, payload in (("another tool", other_tool), ("an unreadable call", unreadable)):
            for attribute, error, why in errors:
                with self.subTest(call=name, error=why):
                    patch = (mock.patch.object(self.adapter, attribute, error)
                             if attribute == "POLICY_ERROR"
                             else mock.patch.object(policy, attribute, side_effect=error))
                    with patch:
                        status, out, err, records = self.answer(payload)
                    self.assertEqual(status, 2, out + err)
                    reason = json.loads(out)["reason"]
                    self.assertEqual(json.loads(out)["decision"], "deny")
                    self.assertTrue(reason.startswith("Policy hook error (failing closed): "),
                                    reason)
                    self.assertIn(why, reason)
                    self.assertIn(reason, err)
                    self.assertEqual(records, [])
            with self.subTest(call=name, check="truncation"):
                status, out, err, records = self.answer(dict(payload, toolInputTruncated=True))
                self.assertEqual(status, 2, out + err)
                self.assertTrue(json.loads(out)["reason"].startswith("Policy hook error"))
                self.assertIn("truncated", json.loads(out)["reason"])
                self.assertEqual(records, [])
            with self.subTest(call=name, check="event"):
                event = dict(payload, hookEventName="post_tool_use",
                             hook_event_name="PostToolUse")
                self.assertEqual(self.answer(event), (0, "", "", []))


class GrokTruncatedInputTest(unittest.TestCase):
    """#1219: Grok Build cuts the long strings of a large `toolInput` and says so in
    `toolInputTruncated`. The user guide (Hooks, Writing Hook Scripts, Input): the payload
    "also always includes `toolUseId` and `toolInputTruncated`", and SENTENCE. So a PreToolUse
    call is judged only when the field is the JSON value `false`; any other call is denied with
    exit 2 and a reason naming truncation, before its tool, command, or path is read."""

    # Verbatim from the guide, Writing Hook Scripts, Input.
    SENTENCE = ("A cut string hides its end, so a guard that checks a string's text should "
                "deny unless `toolInputTruncated` is `false`.")
    ABSENT = object()
    # Every value but the JSON `false`: absent, `true`, null, and values that only look false.
    NOT_FALSE = (ABSENT, True, None, 0, 1, "", "false", "False", [], {})

    def with_flag(self, stdin, value):
        """The payload `stdin` with `toolInputTruncated` set to `value`, or removed."""
        payload = json.loads(stdin)
        if value is self.ABSENT:
            payload.pop("toolInputTruncated", None)
        else:
            payload["toolInputTruncated"] = value
        return json.dumps(payload)

    def truncated(self, stdin, args=(), script="adapter_grok.py", in_process=True):
        """The truncation deny of `stdin`: exit 2, a JSON deny whose reason names truncation and
        the field, the reason on stderr, and no call of either judge of the shared policy."""
        with mock.patch.object(policy, "evaluate_in_time",
                               wraps=policy.evaluate_in_time) as commands, \
                mock.patch.object(policy, "evaluate_file_write",
                                  wraps=policy.evaluate_file_write) as writes:
            result = run_adapter(stdin, args=args, script=script, in_process=in_process)
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        answer = json.loads(result.stdout)
        self.assertEqual(set(answer), {"decision", "reason"})
        self.assertEqual(answer["decision"], "deny")
        for text in ("truncated", "toolInputTruncated", "failing closed"):
            self.assertIn(text, answer["reason"])
        self.assertIn("truncated", result.stderr)
        self.assertEqual(commands.call_args_list + writes.call_args_list, [])
        return answer["reason"]

    def test_a_command_call_not_marked_whole_is_denied(self):
        # AC1: whatever the command, one the policy allows included.
        for command in ("git status", "docker compose down", "gh pr merge 3"):
            for value in self.NOT_FALSE:
                with self.subTest(command=command, value=value):
                    reason = self.truncated(self.with_flag(grok_payload(command), value))
                    self.assertNotIn("Blocked by repository policy", reason)

    def test_the_guides_example_as_printed_is_denied(self):
        # AC1: the printed example leaves out the two fields every payload "also always
        # includes"; a call that really came without the field is not judged.
        self.truncated(GrokWireShapeTest.GUIDE_EXAMPLE)

    def test_truncation_is_denied_before_the_tool_and_the_command_are_read(self):
        # AC1, the order of the denies: the event, then truncation, then the tool (#1177),
        # then the command. Each of these calls would also be denied for its tool or its
        # missing command: the reason is the truncation one.
        for tool in COMMAND_MATCHER_TOOLS + ("run_terminal_command", "read_file", ""):
            for value in (self.ABSENT, True):
                with self.subTest(tool=tool, value=value):
                    reason = self.truncated(self.with_flag(
                        grok_payload("git status", tool=tool), value))
                    self.assertNotIn("no shell command", reason)
        for tool_input in ({}, {"cmd": "git status"}, {"command": 7}, "git status"):
            with self.subTest(tool_input=tool_input):
                reason = self.truncated(self.with_flag(
                    grok_payload("", tool_input=tool_input), True))
                self.assertNotIn("run_terminal_command", reason)
        nameless = json.loads(grok_payload("git status"))
        del nameless["toolName"], nameless["tool_name"], nameless["toolInputTruncated"]
        self.assertNotIn("names no tool", self.truncated(json.dumps(nameless)))

    def test_a_file_tool_call_not_marked_whole_is_denied(self):
        # AC2: an ordinary path and a protected one, in each path key.
        for tool, key in GrokFileToolTest.TOOLS:
            for path in ("README.md", ".claude/settings.json"):
                for value in self.NOT_FALSE:
                    with self.subTest(tool=tool, path=path, value=value):
                        reason = self.truncated(self.with_flag(
                            file_payload(tool, {key: path}), value), args=("file-tools",))
                        self.assertNotIn(path, reason)

    def test_a_file_tool_call_is_denied_before_any_path_is_read(self):
        # AC2: a call with no readable path is denied for truncation, not for its path, and so
        # is a subagent's call whose `subagentType` is no string.
        for tool_input in ({}, {"file_path": ""}, {"path": 7}, "README.md", None):
            for value in (self.ABSENT, True):
                with self.subTest(tool_input=tool_input, value=value):
                    reason = self.truncated(self.with_flag(
                        file_payload("search_replace", tool_input), value),
                        args=("file-tools",))
                    self.assertNotIn("file path", reason)
        stdin = file_payload("write", {"file_path": "README.md"}, subagent="implementer")
        payload = json.loads(self.with_flag(stdin, True))
        payload["subagentType"] = ["implementer"]
        self.assertNotIn("subagentType must be",
                         self.truncated(json.dumps(payload), args=("file-tools",)))

    def test_a_real_process_denies_on_both_entries(self):
        # AC1 and AC2 in a real interpreter, as the hook runs.
        self.truncated(self.with_flag(grok_payload("git status"), True), in_process=False)
        self.truncated(self.with_flag(file_payload("write", {"file_path": "README.md"}),
                                      self.ABSENT), args=("file-tools",), in_process=False)

    def test_other_events_keep_no_opinion_whatever_the_field_holds(self):
        # The event check comes first: only PreToolUse blocks, so no other event is denied.
        for event in ("post_tool_use", "stop", "subagent_stop", "session_start"):
            for value in (self.ABSENT, True, False):
                with self.subTest(event=event, value=value):
                    for stdin, args in (
                            (grok_payload("docker compose down", event=event), ()),
                            (file_payload("write", {"file_path": ".git/x"}, event=event),
                             ("file-tools",))):
                        result = run_adapter(self.with_flag(stdin, value), args=args)
                        self.assertEqual((result.returncode, result.stdout), (0, ""),
                                         result.stderr)

    def test_only_false_lets_a_command_reach_the_policy(self):
        # AC3: with `false` the command gets the answer of the shared policy, as on the base;
        # the same payload with `true` is denied for truncation.
        import adapter_grok
        for command in ("git status", "gh pr merge 3", "docker compose down", "git add -A"):
            with self.subTest(command=command):
                decision = policy.evaluate(command, policy.load_config())
                stdin = grok_payload(command)
                self.assertIs(json.loads(stdin)["toolInputTruncated"], False)
                with mock.patch.object(policy, "evaluate_in_time",
                                       wraps=policy.evaluate_in_time) as evaluate:
                    result = run_adapter(stdin)
                self.assertEqual([call.args[0] for call in evaluate.call_args_list], [command])
                if decision.action == "allow":
                    self.assertEqual((result.returncode, result.stdout), (0, ""), result.stderr)
                else:
                    self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                    self.assertEqual(json.loads(result.stdout), {
                        "decision": decision.action,
                        "reason": (f"Blocked by repository policy: {decision.reason}"
                                   if decision.action == "deny"
                                   else adapter_grok.ASK_REASON.format(decision.reason))})
                self.truncated(self.with_flag(stdin, True))

    def test_only_false_lets_a_file_write_reach_the_policy(self):
        # AC3 on the file-tool entry: the answer of policy.evaluate_file_write, as on the base.
        import adapter_grok
        for path, agent in (("README.md", None), (".claude/settings.json", None),
                            (".git/config", "implementer"), ("README.md", "reviewer")):
            with self.subTest(path=path, agent=agent):
                decision = policy.evaluate_file_write("write", path, policy.load_config(),
                                                      agent=agent, cwd=str(REPO_ROOT))
                stdin = file_payload("write", {"file_path": path}, subagent=agent)
                self.assertIs(json.loads(stdin)["toolInputTruncated"], False)
                result = run_file_tools(stdin)
                if decision.action == "allow":
                    self.assertEqual((result.returncode, result.stdout), (0, ""), result.stderr)
                else:
                    self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                    self.assertEqual(json.loads(result.stdout), {
                        "decision": decision.action,
                        "reason": (f"Blocked by repository policy: {decision.reason}"
                                   if decision.action == "deny"
                                   else adapter_grok.FILE_ASK_REASON.format(decision.reason))})
                self.truncated(self.with_flag(stdin, True), args=("file-tools",))

    def test_the_adapter_quotes_the_guides_sentence(self):
        # AC4 (doc): the module docstring carries the sentence, character for character.
        import adapter_grok
        self.assertIn(f'"{self.SENTENCE}"', adapter_grok.__doc__)


# The Grok payloads captured live on 2026-12-13 (#1384; fixtures/grok/README.md says how). The
# capture ran in a scratch repository redacted to CAPTURED_WORKSPACE.
GROK_FIXTURE = Path(__file__).resolve().parent / "fixtures" / "grok" / "payloads.json"
CAPTURED_WORKSPACE = "/workspace/repo"
GROK_CLI_VERSION = "grok 2.0.15 (public 1.0.106)"
CAPTURED_TOOLS = ("GetDynamicTools", "write", "search_replace", "Delete",
                  "run_terminal_command")


def captured(tool, workspace, file_path=None, subagent=None):
    """The payload of `tool` as captured, its redacted workspace replaced by `workspace` and,
    when given, the `file_path` of `toolInput` and of its alias `tool_input` by `file_path`;
    `subagent` adds `subagentType`, which a main-session capture lacks."""
    text = GROK_FIXTURE.read_text(encoding="utf-8")
    text = text.replace(CAPTURED_WORKSPACE, json.dumps(str(workspace))[1:-1])
    payload = json.loads(text)["payloads"][tool]
    if file_path is not None:
        for key in ("toolInput", "tool_input"):
            payload[key]["file_path"] = file_path
    if subagent is not None:
        payload["subagentType"] = subagent
    return payload


class GrokCapturedFileToolTest(unittest.TestCase):
    """#1384: the file tools a live Grok Build capture logged (`write`, `search_replace`,
    `Delete`, `GetDynamicTools`), judged from their captured payloads, and `CallDynamicTool`,
    whose payload was not captured."""

    PROTECTED = (".grok/hooks/policy.json", ".claude/settings.json", ".git/config",
                 ".agents/state/records.jsonl", ".cursor/hooks.json")

    def setUp(self):
        self.root = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.root)
        (self.root / "notes.txt").write_text("alpha\n", encoding="utf-8")

    def answer(self, payload):
        """(decision, reason) of the file-tool entry; (None, None) when it said nothing."""
        result = run_file_tools(json.dumps(payload), cwd=self.root)
        if (result.returncode, result.stdout) == (0, ""):
            return None, None
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        answer = json.loads(result.stdout)
        self.assertEqual(set(answer), {"decision", "reason"})
        return answer["decision"], answer["reason"]

    def expected(self, tool, path, agent=None):
        """The Grok answer for policy.evaluate_file_write's decision on `path`."""
        import adapter_grok
        judged = policy.evaluate_file_write(tool, path, policy.load_config(), agent=agent,
                                            cwd=str(self.root))
        return {"allow": (None, None),
                "ask": ("ask", adapter_grok.FILE_ASK_REASON.format(judged.reason)),
                "deny": ("deny", f"Blocked by repository policy: {judged.reason}")}[judged.action]

    def test_the_fixtures_hold_the_captured_payloads_with_their_cli_version(self):
        # AC4: the payloads as Grok Build sent them, with the CLI version, redacted.
        data = json.loads(GROK_FIXTURE.read_text(encoding="utf-8"))
        self.assertEqual(data["grok_cli_version"], GROK_CLI_VERSION)
        self.assertEqual(tuple(data["payloads"]), CAPTURED_TOOLS)
        for tool, payload in data["payloads"].items():
            with self.subTest(tool=tool):
                self.assertEqual((payload["toolName"], payload["tool_name"]), (tool, tool))
                self.assertEqual(payload["hookEventName"], "pre_tool_use")
                self.assertEqual(payload["hook_event_name"], "PreToolUse")
                self.assertIs(payload["toolInputTruncated"], False)
                self.assertEqual(payload["toolInput"], payload["tool_input"])
                self.assertEqual(payload["workspaceRoot"], CAPTURED_WORKSPACE)
        self.assertEqual(data["payloads"]["Delete"]["toolInput"],
                         {"file_path": f"{CAPTURED_WORKSPACE}/notes.txt"})
        self.assertEqual(data["payloads"]["GetDynamicTools"]["toolInput"],
                         {"namespace": "cursor", "toolName": "Delete"})
        text = GROK_FIXTURE.read_text(encoding="utf-8")
        for leak in ("/home/", "/Users/", "@"):
            self.assertNotIn(leak, text)
        readme = (GROK_FIXTURE.parent / "README.md").read_text(encoding="utf-8")
        self.assertIn(GROK_CLI_VERSION, readme)

    def test_captured_write_and_search_replace_are_judged_as_writes(self):
        # AC4: the captured `write` and `search_replace` payloads, as sent, are decided by
        # policy.evaluate_file_write, for the main session and for a subagent.
        for tool in ("write", "search_replace"):
            for path in (str(self.root / "notes.txt"),) + self.PROTECTED:
                for agent in (None, "implementer"):
                    with self.subTest(tool=tool, path=path, agent=agent):
                        self.assertEqual(self.answer(captured(tool, self.root, path, agent)),
                                         self.expected(tool, path, agent))
        self.assertEqual(self.answer(captured("write", self.root)), (None, None))

    def test_a_captured_delete_is_judged_as_a_write_of_its_file_path(self):
        # AC2: a subagent's delete of a protected path is denied, the main session's is asked,
        # and an ordinary file is left to Grok Build's own permission rules.
        self.assertEqual(self.answer(captured("Delete", self.root)), (None, None))
        for path in self.PROTECTED + tuple(str(self.root / p) for p in self.PROTECTED):
            with self.subTest(path=path):
                denied = self.answer(captured("Delete", self.root, path, "implementer"))
                self.assertEqual(denied, self.expected("Delete", path, "implementer"))
                self.assertEqual(denied[0], "deny")
                asked = self.answer(captured("Delete", self.root, path))
                self.assertEqual(asked, self.expected("Delete", path))
                self.assertEqual(asked[0], "ask")
        reviewer = self.answer(captured("Delete", self.root, subagent="reviewer"))
        self.assertEqual(reviewer[0], "deny")
        self.assertIn("read-only", reviewer[1])

    def test_a_captured_delete_of_a_directory_holding_a_protected_path_is_judged(self):
        # #1403 AC1: the captured `Delete` payload names a directory in `file_path`; one that
        # is or holds a protected path is denied to a subagent and asked of the main session,
        # naming that path, while a directory holding none is left to Grok Build.
        for rel in (".git/config", ".claude/settings.json", ".grok/hooks/policy.json"):
            (self.root / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.root / rel).write_text("x\n", encoding="utf-8")
        (self.root / "docs").mkdir()
        cases = ((".claude", ".claude/settings.json"),
                 (str(self.root / ".grok"), self.root / ".grok" / "hooks"),
                 (str(self.root), self.root / ".git"))
        for path, held in cases:
            with self.subTest(path=path):
                denied = self.answer(captured("Delete", self.root, path, "implementer"))
                self.assertEqual(denied[0], "deny", denied[1])
                self.assertIn(str(held), denied[1])
                asked = self.answer(captured("Delete", self.root, path))
                self.assertEqual(asked[0], "ask", asked[1])
                self.assertIn(str(held), asked[1])
        for agent in (None, "implementer"):
            self.assertEqual(self.answer(captured("Delete", self.root, "docs", agent)),
                             (None, None))

    def test_a_delete_asks_evaluate_file_write_with_the_tool_and_path(self):
        # AC2: the judge is asked about the `Delete` tool and its path, as for a write.
        path = str(self.root / ".git" / "config")
        with mock.patch.object(policy, "evaluate_file_write",
                               return_value=policy.Decision("deny", "a sentinel")) as judge:
            self.assertEqual(self.answer(captured("Delete", self.root, path, "implementer")),
                             ("deny", "Blocked by repository policy: a sentinel"))
        self.assertTrue(judge.call_args_list)
        for call in judge.call_args_list:
            self.assertEqual(call.args[0], "Delete")
            self.assertEqual(call.kwargs["agent"], "implementer")
        self.assertEqual(judge.call_args_list[0].args[1], path)

    def dynamic_call(self, tool_input, subagent=None):
        """A `CallDynamicTool` call in the envelope of the captured `Delete`: no payload of it
        was captured, so its `toolInput` is a guess the adapter must not trust."""
        payload = captured("Delete", self.root, subagent=subagent)
        for key, value in (("toolName", "CallDynamicTool"), ("tool_name", "CallDynamicTool"),
                           ("toolInput", tool_input), ("tool_input", tool_input)):
            payload[key] = value
        return payload

    def test_a_dynamic_tool_call_is_denied_naming_the_tool(self):
        # AC3: with no recorded payload shape, the call is denied whatever its input holds, a
        # path that would be allowed included, and the reason names the tool.
        for tool_input in ({"file_path": "notes.txt"},
                           {"namespace": "cursor", "toolName": "Delete",
                            "arguments": {"file_path": "notes.txt"}},
                           {"namespace": "cursor", "toolName": "Delete"}, {}):
            for subagent in (None, "implementer"):
                with self.subTest(tool_input=tool_input, subagent=subagent):
                    decision, reason = self.answer(self.dynamic_call(tool_input, subagent))
                    self.assertEqual(decision, "deny")
                    self.assertIn("CallDynamicTool", reason)
                    self.assertIn("no live payload shape is recorded", reason)

    def test_a_dynamic_tool_call_is_denied_on_either_key(self):
        # AC3: one key naming CallDynamicTool is enough, whatever the other names.
        for key in TOOL_NAME_KEYS_UNDER_TEST:
            with self.subTest(key=key):
                payload = captured("write", self.root)
                payload[key] = "CallDynamicTool"
                decision, reason = self.answer(payload)
                self.assertEqual(decision, "deny")
                self.assertIn("CallDynamicTool", reason)

    def recorded_answer(self, payload):
        """(decision, reason, records) of the file-tool entry, its agent records (#584) written
        to a scratch file, never to the checkout's own records."""
        with tempfile.TemporaryDirectory() as tmp:
            records = Path(tmp) / "records.jsonl"
            with mock.patch.dict(os.environ, {session_records.ENV_FILE: str(records)}):
                decision, reason = self.answer(payload)
            lines = ([json.loads(line) for line in records.read_text().splitlines()]
                     if records.is_file() else [])
        return decision, reason, lines

    def dynamic_shapes(self):
        """`CallDynamicTool` calls of every input shape: missing, empty, unexpected or not an
        object, and the tool named on either key alone, the other absent or naming `write`."""
        missing = self.dynamic_call({})
        del missing["toolInput"], missing["tool_input"]
        shapes = {"missing": missing, "empty": self.dynamic_call({}),
                  "unexpected": self.dynamic_call({"namespace": "cursor", "toolName": "Delete",
                                                   "arguments": {"file_path": "notes.txt"}}),
                  "not an object": self.dynamic_call("notes.txt"),
                  "a file path": self.dynamic_call({"file_path": "notes.txt"})}
        for key in TOOL_NAME_KEYS_UNDER_TEST:
            other = next(k for k in TOOL_NAME_KEYS_UNDER_TEST if k != key)
            absent = self.dynamic_call({"file_path": "notes.txt"})
            del absent[other]
            shapes[f"{key} alone"] = absent
            beside = captured("write", self.root)
            beside[key] = "CallDynamicTool"
            shapes[f"{key} beside write"] = beside
        return shapes

    def test_a_dynamic_tool_call_is_a_recorded_policy_deny(self):
        # A policy deny, not an adapter error: the reason names the tool and says its payload
        # is not yet recorded, and the deny is written to the agent records like any other.
        for shape, payload in self.dynamic_shapes().items():
            for subagent in (None, "implementer"):
                with self.subTest(shape=shape, subagent=subagent):
                    if subagent is not None:
                        payload = dict(payload, subagentType=subagent)
                    decision, reason, records = self.recorded_answer(payload)
                    self.assertEqual(decision, "deny")
                    self.assertFalse(reason.startswith("Policy hook error"), reason)
                    self.assertTrue(reason.startswith("Blocked by repository policy: "), reason)
                    self.assertIn("'CallDynamicTool'", reason)
                    self.assertIn("no live payload shape is recorded for it yet", reason)
                    self.assertEqual(
                        [(r["action"], r["runtime"], r["command"], r.get("agent_type"))
                         for r in records],
                        [("deny", "grok", "CallDynamicTool", subagent)])
                    self.assertEqual(records[0]["reason"],
                                     reason.removeprefix("Blocked by repository policy: "))

    def test_a_dynamic_tool_call_with_a_cut_input_is_still_denied(self):
        # The truncation rule (#1219) still comes first: a cut input is denied before the
        # tool's own deny, whatever the tool.
        payload = self.dynamic_call({"file_path": "notes.txt"})
        payload["toolInputTruncated"] = True
        decision, reason = self.answer(payload)
        self.assertEqual(decision, "deny")
        self.assertIn("truncated", reason)

    def test_a_dynamic_tool_call_on_the_command_entry_is_denied_naming_the_tool(self):
        result = run_adapter(json.dumps(self.dynamic_call({"command": "echo done"})),
                             cwd=self.root)
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertEqual(json.loads(result.stdout)["decision"], "deny")
        self.assertIn("CallDynamicTool", result.stdout)

    def test_get_dynamic_tools_only_lists_tools_and_is_not_denied(self):
        # AC3: the captured `GetDynamicTools` names a namespace and a tool to list, no file:
        # the file-tool entry gives it no opinion, for the main session and a subagent.
        for subagent in (None, "implementer", "reviewer"):
            with self.subTest(subagent=subagent):
                self.assertEqual(self.answer(captured("GetDynamicTools", self.root,
                                                      subagent=subagent)), (None, None))

    def test_get_dynamic_tools_with_a_cut_input_is_still_denied(self):
        # The truncation rule (#1219) comes first on the file-tool entry, for every tool.
        payload = captured("GetDynamicTools", self.root)
        payload["toolInputTruncated"] = True
        self.assertEqual(self.answer(payload)[0], "deny")

    def test_get_dynamic_tools_beside_another_tool_name_is_judged_as_that_tool(self):
        # Both keys must name the listing tool: a disagreeing payload is judged for its path.
        payload = captured("Delete", self.root, ".git/config", "implementer")
        payload["toolName"] = "GetDynamicTools"
        self.assertEqual(self.answer(payload)[0], "deny")

    def test_get_dynamic_tools_on_one_key_alone_is_not_let_through(self):
        # Grok Build sends both tool keys: one naming the listing tool with the other absent
        # is no captured shape, so it is judged as a file tool, and names no path.
        for key in TOOL_NAME_KEYS_UNDER_TEST:
            with self.subTest(absent=key):
                payload = captured("GetDynamicTools", self.root)
                del payload[key]
                self.assertEqual(self.answer(payload)[0], "deny")

    def test_the_captured_shell_call_is_judged_as_a_command(self):
        result = run_adapter(json.dumps(captured("run_terminal_command", self.root)),
                             cwd=self.root)
        self.assertEqual((result.returncode, result.stdout), (0, ""), result.stderr)


# The payload keys that name the tool (adapter_grok.TOOL_NAME_KEYS).
TOOL_NAME_KEYS_UNDER_TEST = ("toolName", "tool_name")


@runtime_table.skip_unless_listed("grok")
class GrokProjectHookFileTest(unittest.TestCase):
    """The template's `.grok/hooks/policy.json`, which the installer writes once into a project
    that lists the runtime (`runtimes`, #745); the path comes from the installer's table."""

    def config(self):
        hook_file = REPO_ROOT / runtime_table.files("grok", "project")[0]
        return json.loads(hook_file.read_text(encoding="utf-8"))

    def file_tool_entry(self):
        # Found by its argument, in either form: the anchored form is asserted on its own.
        entries = [entry for entry in self.config()["hooks"]["PreToolUse"]
                   if any(handler["command"].endswith(" file-tools")
                          for handler in adapter_handlers(entry))]
        self.assertEqual(len(entries), 1, f"one PreToolUse entry must run the adapter with "
                                          f"file-tools: {self.config()}")
        return entries[0]

    def shell_handler(self):
        # #1344 AC1: found by its command, wherever a project's own handlers put it.
        found = [(entry, handler) for entry in self.config()["hooks"]["PreToolUse"]
                 for handler in entry["hooks"] if handler["command"] == COMMAND]
        self.assertEqual(len(found), 1, f"one PreToolUse handler must run {COMMAND}: "
                                        f"{self.config()}")
        entry, handler = found[0]
        self.assertIn("Bash", entry["matcher"].split("|"), entry)
        return handler

    @unittest.skipUnless((REPO_ROOT / "scripts" / "install_migrations.json").exists(),
                         "the project owns its hook file: an update adds a missing entry and "
                         "never changes the command entry a project already has")
    def test_the_command_hook_fails_closed_on_every_tool_that_runs_a_command(self):
        # #1177 AC1. PreToolUse must hold its two entries; other events (the Stop,
        # SubagentStop, and SubagentStart entries of #1127) may sit beside it. The matcher is a
        # list of exact names (Matcher Syntax), in the form of the file-tool entry: the shell
        # tool and the four other tools that run a command. Key Fields: "A handler with
        # `"failClosed": true` blocks when its run fails."
        hooks = self.config()["hooks"]
        self.assertIn("PreToolUse", hooks)
        self.assertEqual(hooks["PreToolUse"][0], {
            "matcher": "|".join(COMMAND_MATCHER_TOOLS),
            "hooks": [{"type": "command", "command": COMMAND,
                       "timeout": 10, "failClosed": True}],
        })
        self.assertEqual(hooks["PreToolUse"][0]["matcher"],
                         "Bash|monitor|workflow|scheduler_create|kill_command_or_subagent")
        self.assertEqual(len(hooks["PreToolUse"]), 2)

    def test_the_file_tool_hook_selects_every_grok_edit_tool(self):
        # #1213 AC1: the guide's Tool Name Aliases name each edit tool a matcher must select.
        entry = self.file_tool_entry()
        # A matcher of letters, digits, `_` and `|` is a list of exact names (Matcher Syntax).
        self.assertRegex(entry["matcher"], r"^[A-Za-z0-9_|]+$")
        self.assertLessEqual(set(GROK_EDIT_TOOLS), set(entry["matcher"].split("|")))

    def test_the_file_tool_hook_fails_closed(self):
        # Key Fields: "A handler with `"failClosed": true` blocks when its run fails. A
        # timeout, a crash, a spawn failure, or a reply it could not read ... then denies".
        # A project's own handlers in the entry are not the template's (#1344).
        handler = adapter_handlers(self.file_tool_entry())
        self.assertEqual(handler, [{"type": "command", "command": FILE_TOOLS_COMMAND,
                                    "timeout": 10, "failClosed": True}])

    def test_the_hook_timeout_covers_the_evaluation_budget(self):
        # A hook past its timeout fails open: the adapter must answer well before it. A
        # project's own handlers keep the timeouts the project gave them (#1344).
        for entry in self.config()["hooks"]["PreToolUse"]:
            for handler in adapter_handlers(entry):
                with self.subTest(matcher=entry["matcher"], command=handler["command"]):
                    self.assertGreaterEqual(handler["timeout"], 3 * policy.EVALUATION_BUDGET)

    def test_the_hook_command_runs_from_the_workspace(self):
        # Grok runs a command hook in the workspace root, through a shell (Hooks, Key Fields),
        # here a root holding a copy of the policy without the project's file (#1350).
        command = self.shell_handler()["command"]
        root = policy_isolation.policy_copy().parents[1]
        result = subprocess.run(["bash", "-c", command], input=grok_payload("git merge x"),
                                capture_output=True, text=True, cwd=root, timeout=30,
                                env=without_hook_root())
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertEqual(json.loads(result.stdout)["decision"], "deny")
        # #1385 AC4: each adapter command is anchored on AGENTS_HOOK_ROOT (the guide's
        # Using variables: "Both `command` and `url` support `${VAR}` and `$VAR` expansion"):
        # with AGENTS_HOOK_ROOT set it runs that checkout's adapter, and without it the adapter
        # of the directory the hook runs in, the workspace root. Kept in this test, so the
        # number of runtime-gated tests test_shipped_files.py counts stays the same. The
        # commands are the template adapter's, beside a project's own handlers (#1344).
        commands = [handler["command"] for entry in self.config()["hooks"]["PreToolUse"]
                    for handler in adapter_handlers(entry)]
        self.assertEqual(commands, [COMMAND, FILE_TOOLS_COMMAND])
        with tempfile.TemporaryDirectory() as tmp:
            for root in ("hook-root", "workspace"):
                stub = Path(tmp, root, ".agents", "policy", "adapter_grok.py")
                stub.parent.mkdir(parents=True)
                stub.write_text(f"import sys\nprint({root!r}, *sys.argv[1:])\n")
            env = without_hook_root()
            for command in commands:
                for hook_root, ran in ((None, "workspace"), (str(Path(tmp, "hook-root")),
                                                             "hook-root")):
                    with self.subTest(command=command, hook_root=hook_root):
                        run_env = dict(env, **({"AGENTS_HOOK_ROOT": hook_root}
                                               if hook_root else {}))
                        result = subprocess.run(["bash", "-c", command], env=run_env,
                                                cwd=Path(tmp, "workspace"), capture_output=True,
                                                text=True, timeout=30)
                        self.assertEqual(result.returncode, 0, result.stderr)
                        self.assertEqual(result.stdout.split()[0], ran)

    def test_the_hook_command_runs_the_copy_under_a_hook_root(self):
        # A Grok session sets AGENTS_HOOK_ROOT to the main checkout (#1385): the hook run above
        # must still start the copy's adapter (#1350 AC1). The real checkout's adapter denies
        # this line too, so a stand-in that allows is what tells the two runs apart.
        with tempfile.TemporaryDirectory() as tmp:
            stub = Path(tmp, ".agents", "policy", "adapter_grok.py")
            stub.parent.mkdir(parents=True)
            stub.write_text("print('{\"decision\": \"allow\"}')\n")
            for hook_root in (str(REPO_ROOT), tmp):
                with self.subTest(hook_root=hook_root), \
                        mock.patch.dict(os.environ, {"AGENTS_HOOK_ROOT": hook_root}):
                    self.test_the_hook_command_runs_from_the_workspace()


# A project's own handler, as NeoTDF's Bash entry runs a pre-check before the template adapter
# (ntsrigaud/NeoTDF#381): its timeout is the project's, below the adapter's budget.
PROJECT_HANDLER = {"type": "command", "command": "python3 .grok/hooks/adapter_grok_project.py",
                   "timeout": 5, "failClosed": True}


class GrokProjectHandlerHookFileTest(GrokProjectHookFileTest):
    """#1344 AC1: the hook-file tests on a project file holding a project handler before each
    template handler. They check that the template's handlers are there, not that they are the
    only ones, so `install.sh --update` keeps the project's handlers and its tests pass."""

    def config(self):
        config = super().config()
        for entry in config["hooks"]["PreToolUse"]:
            entry["hooks"].insert(0, dict(PROJECT_HANDLER))
        return config

    @unittest.skip("pins the template's own file, which holds no project handler")
    def test_the_command_hook_fails_closed_on_every_tool_that_runs_a_command(self):
        pass


def without_handler(command):
    """A change to the PreToolUse entries that drops each handler running `command`."""
    def change(entries):
        for entry in entries:
            entry["hooks"] = [h for h in entry["hooks"] if h["command"] != command]
    return change


@runtime_table.skip_unless_listed("grok")
class GrokHookFileMissingHandlerTest(unittest.TestCase):
    """#1344 AC2: a project file that lacks a template handler, or holds a wrong one, still
    fails the hook-file tests, which name what is missing."""

    def assert_fails(self, test_name, change, named):
        case = GrokProjectHandlerHookFileTest(test_name)
        config = case.config()
        change(config["hooks"]["PreToolUse"])
        case.config = lambda: copy.deepcopy(config)
        with self.assertRaises(AssertionError) as caught:
            getattr(case, test_name)()
        self.assertIn(named, str(caught.exception))

    def test_a_file_without_the_shell_adapter_fails(self):
        self.assert_fails("test_the_hook_command_runs_from_the_workspace",
                          without_handler(COMMAND), COMMAND)

    def test_a_file_without_the_file_tool_entry_fails(self):
        def drop(entries):
            entries[:] = [entry for entry in entries
                          if FILE_TOOLS_COMMAND not in [h["command"] for h in entry["hooks"]]]
        self.assert_fails("test_the_file_tool_hook_fails_closed", drop, "file-tools")

    def test_a_file_tool_handler_that_fails_open_fails(self):
        def fail_open(entries):
            for entry in entries:
                for handler in entry["hooks"]:
                    if handler["command"] == FILE_TOOLS_COMMAND:
                        handler["failClosed"] = False
        self.assert_fails("test_the_file_tool_hook_fails_closed", fail_open, "failClosed")


@runtime_table.skip_unless_listed("grok")
@unittest.skipUnless((REPO_ROOT / "scripts" / "install_migrations.json").exists(),
                     "the project owns its hook file: an update adds a missing entry and never "
                     "changes the file-tool entry a project already has (#1379)")
class GrokHookFileDeleteTest(unittest.TestCase):
    """#1384: the template's `.grok/hooks/policy.json` routes `Delete` and `CallDynamicTool`
    to the file-tool judge, and leaves out `GetDynamicTools`, which only lists tools."""

    config = GrokProjectHookFileTest.config
    file_tool_entry = GrokProjectHookFileTest.file_tool_entry

    def entries_selecting(self, tool):
        """The PreToolUse entries whose matcher, a list of exact names (Matcher Syntax: "Every
        name is compared exactly"), names `tool`."""
        return [entry for entry in self.config()["hooks"]["PreToolUse"]
                if tool in entry["matcher"].split("|")]

    def test_the_file_tool_hook_selects_delete_and_dynamic_tool_calls(self):
        # #1384 AC1 and AC3: the file-tool entry names `Delete` and `CallDynamicTool` by their
        # exact names, keeps every edit tool and `failClosed`, and leaves out
        # `GetDynamicTools`, which only lists tools.
        entry = self.file_tool_entry()
        self.assertRegex(entry["matcher"], r"^[A-Za-z0-9_|]+$")
        names = entry["matcher"].split("|")
        self.assertIn("Delete", names)
        self.assertIn("CallDynamicTool", names)
        self.assertNotIn("GetDynamicTools", names)
        self.assertLessEqual(set(GROK_EDIT_TOOLS), set(names))
        self.assertIs(entry["hooks"][0]["failClosed"], True)
        for tool in ("Delete", "CallDynamicTool"):
            self.assertEqual(self.entries_selecting(tool), [entry])
        self.assertEqual(self.entries_selecting("GetDynamicTools"), [])

    def test_the_hook_routes_a_captured_delete_and_a_dynamic_call_to_the_judge(self):
        # #1384 AC2 and AC3: the entry that selects each tool runs the adapter, which denies a
        # subagent's delete of a protected path, asks the main session, and denies a
        # `CallDynamicTool` naming the tool.
        def run(tool, payload):
            entries = self.entries_selecting(tool)
            self.assertEqual(len(entries), 1, self.config())
            command = entries[0]["hooks"][0]["command"]
            # The command runs the adapter of its cwd: a copy without the project's file (#1350).
            root = policy_isolation.policy_copy().parents[1]
            result = subprocess.run(["bash", "-c", command], input=json.dumps(payload),
                                    capture_output=True, text=True, cwd=root, timeout=30,
                                    env=without_hook_root())
            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
            return json.loads(result.stdout)
        path = ".grok/hooks/policy.json"
        self.assertEqual(run("Delete", captured("Delete", REPO_ROOT, path,
                                                "implementer"))["decision"], "deny")
        self.assertEqual(run("Delete", captured("Delete", REPO_ROOT, path))["decision"], "ask")
        dynamic = captured("Delete", REPO_ROOT, path)
        dynamic["toolName"] = dynamic["tool_name"] = "CallDynamicTool"
        answer = run("CallDynamicTool", dynamic)
        self.assertEqual(answer["decision"], "deny")
        self.assertIn("CallDynamicTool", answer["reason"])


if __name__ == "__main__":
    unittest.main()
