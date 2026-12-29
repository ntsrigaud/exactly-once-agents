"""Every adapter runs integrity checks (a) and (b) before each shell command (#1718).

Decision 3 of template ADR 0070, "Before each command, every session": the PreToolUse adapter of
each runtime (Claude Code, Grok Build, Antigravity, Neo) runs checks (a) and (b) of the
integrity core (integrity.check_git_directory, ticket 98.1) through hook_io.integrity_denial,
and denies the command for every caller while either fails, naming the file and key and the
maintainer's inspect-and-clean step. The checked checkout is the one the adapter itself lies
in, never the command's working directory, which the agent chooses.

The deny cases run a copy of the policy directory inside a git checkout built here from plain
files (no git process), as a real process, since only a real process shows the exit status
the runtime reads. The clean case runs the adapters of this checkout in process, with the
core's call watched: it must run, start no process, and change no decision.

Run: python3 -m unittest discover -s .agents/policy/tests -p 'test_adapter_integrity.py' -v
"""
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

POLICY_DIR = Path(__file__).resolve().parents[1]
TESTS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(POLICY_DIR))
sys.path.insert(0, str(TESTS_DIR))

import hook_io  # noqa: E402
import integrity  # noqa: E402
import policy_isolation  # noqa: E402
import script_harness  # noqa: E402
import session_records  # noqa: E402
from test_adapter_base_exceptions import denied  # noqa: E402

COMMAND = "git status"  # allowed to every role, so only the check can deny it
RUNTIMES = ("claude", "grok", "antigravity", "neo")
SCRIPTS = {"claude": "adapter_claude.py", "grok": "adapter_grok.py",
           "antigravity": "adapter_agy.py", "neo": "adapter_neo.py"}
# The roles a payload can name: Claude Code's `agent_type` and Grok Build's `subagentType`.
# Antigravity and Neo payloads name none (an unbound call is the main session's).
ROLES = {"claude": (None, "implementer", "reviewer"), "grok": (None, "implementer", "reviewer"),
         "antigravity": (None,), "neo": (None,)}
BUDGET_SECONDS = 0.020  # open question 14's target for the before-each-command check
# Variables that would bind a launched role or start another checkout's adapter.
UNSET = ("AGENT_ROLE", "AGENT_LAUNCH_ID", "AGENTS_HOOK_ROOT")


def setUpModule():
    policy_isolation.isolate_project_policy()
    records = tempfile.TemporaryDirectory()
    unittest.addModuleCleanup(records.cleanup)
    patcher = mock.patch.dict(os.environ, {session_records.ENV_FILE:
                                           str(Path(records.name) / "records.jsonl")})
    patcher.start()
    unittest.addModuleCleanup(patcher.stop)


def payload(runtime, cwd, role=None, command=COMMAND):
    """The documented shell-tool payload of `runtime` for `command` in `cwd`."""
    cwd = str(cwd)
    if runtime == "claude":
        data = {"hook_event_name": "PreToolUse", "tool_name": "Bash",
                "tool_input": {"command": command, "description": "test"}, "cwd": cwd}
        if role:
            data.update(agent_type=role, agent_id="a0123456789abcdef")
        return data
    if runtime == "grok":
        data = {"hookEventName": "pre_tool_use", "sessionId": "s", "cwd": cwd,
                "workspaceRoot": cwd, "toolName": "run_terminal_command",
                "toolInput": {"command": command}, "toolInputTruncated": False}
        if role:
            data["subagentType"] = role
        return data
    if runtime == "antigravity":
        return {"toolCall": {"name": "run_command", "args": {"CommandLine": command}},
                "workspacePaths": [cwd]}
    return {"tool_name": "run_command", "tool_input": {"command": command}, "cwd": cwd}


def reason(runtime, result):
    """The reason the runtime shows: stderr under Claude Code, the JSON reason elsewhere."""
    if runtime == "claude":
        return result.stderr
    try:
        return json.loads(result.stdout).get("reason", "")
    except ValueError:
        return ""


def environment():
    return {key: value for key, value in os.environ.items() if key not in UNSET}


def make_checkout(root):
    """A main checkout at `root`: `.git` with sample hooks and a config, and a copy of the
    policy directory under `.agents/policy`. Returns the common directory."""
    common = root / ".git"
    (common / "hooks").mkdir(parents=True)
    (common / "hooks" / "pre-commit.sample").write_text("#!/bin/sh\n")
    (common / "config").write_text("[core]\n\tbare = false\n")
    policy_isolation.copy_policy(root)
    return common


class CheckoutTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="integrity-adapter-")).resolve()
        self.addCleanup(shutil.rmtree, self.root)
        self.common = make_checkout(self.root)

    def run_adapter(self, runtime, role=None, cwd=None):
        script = self.root / ".agents" / "policy" / SCRIPTS[runtime]
        return subprocess.run([sys.executable, str(script)],
                              input=json.dumps(payload(runtime, cwd or self.root, role)),
                              capture_output=True, text=True, cwd=cwd or self.root,
                              env=environment(), timeout=60, check=False)

    def assert_denied_naming(self, runtime, role, *texts, cwd=None):
        result = self.run_adapter(runtime, role, cwd)
        detail = (f"{runtime} as {role or 'the Lead'}: exit {result.returncode}, "
                  f"stdout {result.stdout[-600:]!r}, stderr {result.stderr[-600:]!r}")
        self.assertTrue(denied(runtime, result), detail)
        shown = reason(runtime, result)
        for text in texts:
            self.assertIn(text, shown, detail)
        return shown


class PlantedHookTest(CheckoutTest):
    """AC1: a non-sample hook in the common git directory denies every role's command."""

    def test_every_adapter_denies_every_role_naming_the_hook_and_the_cleanup(self):
        hook = self.common / "hooks" / "post-merge"
        hook.write_text("#!/bin/sh\ntouch /tmp/planted\n")
        for runtime in RUNTIMES:
            for role in ROLES[runtime]:
                with self.subTest(runtime=runtime, role=role):
                    self.assert_denied_naming(runtime, role, str(hook), "maintainer",
                                              "inspect", "template ADR 0070")

    def test_the_checkout_checked_is_the_adapters_not_the_commands_directory(self):
        hook = self.common / "hooks" / "pre-push"
        hook.write_text("#!/bin/sh\n")
        elsewhere = Path(tempfile.mkdtemp(prefix="integrity-elsewhere-")).resolve()
        self.addCleanup(shutil.rmtree, elsewhere)
        for runtime in RUNTIMES:
            with self.subTest(runtime=runtime):
                self.assert_denied_naming(runtime, None, str(hook), cwd=elsewhere)


class ProgramKeyTest(CheckoutTest):
    """AC2: a program key in `<common>/config` or a worktree's `config.worktree` denies."""

    def test_a_program_key_in_the_common_config_is_named_with_its_file(self):
        config = self.common / "config"
        config.write_text("[core]\n\tbare = false\n\tfsmonitor = /tmp/run-me\n")
        for runtime in RUNTIMES:
            with self.subTest(runtime=runtime):
                self.assert_denied_naming(runtime, None, f"{config}:3", "core.fsmonitor",
                                          "maintainer")

    def test_a_program_key_in_a_worktree_config_is_named_with_its_file(self):
        git_dir = self.common / "worktrees" / "agent-1"
        git_dir.mkdir(parents=True)
        (git_dir / "commondir").write_text("../..\n")
        config = git_dir / "config.worktree"
        config.write_text('[alias]\n\tst = "!sh -c id"\n')
        for runtime in RUNTIMES:
            with self.subTest(runtime=runtime):
                self.assert_denied_naming(runtime, None, f"{config}:2", "alias.st",
                                          "maintainer")


class CleanDirectoryTest(unittest.TestCase):
    """AC3: on a clean git directory the check runs, starts no process, changes nothing."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="integrity-clean-")).resolve()
        self.addCleanup(shutil.rmtree, self.root)
        common = self.root / ".git"
        (common / "hooks").mkdir(parents=True)
        (common / "hooks" / "pre-commit.sample").write_text("#!/bin/sh\n")
        (common / "config").write_text("[core]\n\tbare = false\n")
        (self.root / "work").mkdir()
        self.outside = Path(tempfile.mkdtemp(prefix="integrity-outside-")).resolve()
        self.addCleanup(shutil.rmtree, self.outside)

    @staticmethod
    def refusing_patches(violations):
        def refuse(*args, **kwargs):
            violations.append(args)
            raise AssertionError(f"the check started a process or a connection: {args!r}")

        targets = [(subprocess, "Popen"), (os, "system"), (os, "fork"), (os, "execv"),
                   (os, "execve"), (os, "posix_spawn"), (os, "posix_spawnp"),
                   (socket, "socket"), (socket, "create_connection")]
        return [mock.patch.object(module, name, refuse) for module, name in targets
                if hasattr(module, name)]

    def watched(self, calls, violations):
        real = integrity.check_git_directory

        def check(start):
            patches = self.refusing_patches(violations)
            for patch in patches:
                patch.start()
            try:
                findings = real(start)
            finally:
                for patch in reversed(patches):
                    patch.stop()
            calls.append((Path(start), findings))
            return findings
        return check

    def run_in_process(self, runtime, command):
        stdin = json.dumps(payload(runtime, self.root / "work", command=command))
        return script_harness.run_script(POLICY_DIR / SCRIPTS[runtime], input=stdin,
                                         cwd=self.root / "work", env=environment())

    def test_each_adapter_runs_the_check_without_a_process_and_keeps_its_decision(self):
        for runtime in RUNTIMES:
            for command in ("git status", "gh pr merge 1", "docker compose down"):
                with self.subTest(runtime=runtime, command=command):
                    # Without the check: an adapter directory outside any checkout.
                    with mock.patch.object(hook_io, "ADAPTER_DIRECTORY", self.outside,
                                           create=True):
                        plain = self.run_in_process(runtime, command)
                    calls, violations = [], []
                    with mock.patch.object(hook_io, "ADAPTER_DIRECTORY", self.root / "work",
                                           create=True), \
                            mock.patch.object(integrity, "check_git_directory",
                                              self.watched(calls, violations)):
                        checked = self.run_in_process(runtime, command)
                    self.assertEqual(calls, [(self.root / "work", [])])
                    self.assertEqual(violations, [])
                    self.assertEqual(
                        (checked.returncode, checked.stdout, checked.stderr),
                        (plain.returncode, plain.stdout, plain.stderr))

    def test_the_check_stays_within_the_budget_in_a_new_interpreter(self):
        for number in range(20):
            git_dir = self.root / ".git" / "worktrees" / f"wt-{number}"
            git_dir.mkdir(parents=True)
            (git_dir / "commondir").write_text("../..\n")
            (git_dir / "config.worktree").write_text("[core]\n\tsparseCheckout = false\n")
        # The adapters import the policy anyway: what the check adds is hook_io's import,
        # the core's import, and the call.
        program = ("import sys, time\nsys.path.insert(0, sys.argv[1])\nimport policy\n"
                   "began = time.perf_counter()\nimport hook_io\n"
                   "answer = hook_io.integrity_denial(sys.argv[2])\n"
                   "print(time.perf_counter() - began)\nprint(repr(answer))\n")
        times = []
        for _ in range(5):
            result = subprocess.run([sys.executable, "-c", program, str(POLICY_DIR),
                                     str(self.root / "work")], capture_output=True, text=True,
                                    timeout=60, check=False)
            self.assertEqual(result.returncode, 0, result.stderr[-2000:])
            seconds, answer = result.stdout.splitlines()
            self.assertEqual(answer, "None")
            times.append(float(seconds))
        self.assertLess(min(times), BUDGET_SECONDS, times)

    def test_a_copy_outside_any_checkout_has_no_git_directory_to_check(self):
        with mock.patch.object(integrity, "check_git_directory",
                               side_effect=AssertionError("checked outside a checkout")):
            self.assertIsNone(hook_io.integrity_denial(self.outside))


class FailClosedTest(unittest.TestCase):
    """AC4: a core that raises, or cannot be imported, denies like any adapter error."""

    BROKEN = {
        "a core whose check raises": {
            "integrity.py": "def check_git_directory(start):\n"
                            "    raise RuntimeError('a broken core')\n"},
        "a core that raises on import": {"integrity.py": "raise RuntimeError('broken')\n"},
        "a core whose check answers no list": {
            "integrity.py": "def check_git_directory(start):\n    return 'clean'\n"},
        "a missing core": {"integrity.py": None},
        "a missing hook_io": {"hook_io.py": None},
    }

    def run_broken(self, runtime, files):
        root = Path(tempfile.mkdtemp(prefix="integrity-broken-")).resolve()
        self.addCleanup(shutil.rmtree, root)
        make_checkout(root)
        copy = root / ".agents" / "policy"
        for name, text in files.items():
            if text is None:
                (copy / name).unlink()
            else:
                (copy / name).write_text(text)
        return subprocess.run([sys.executable, str(copy / SCRIPTS[runtime])],
                              input=json.dumps(payload(runtime, root)), capture_output=True,
                              text=True, cwd=root, env=environment(), timeout=60, check=False)

    def test_every_adapter_denies_when_the_core_fails(self):
        for runtime in RUNTIMES:
            for label, files in self.BROKEN.items():
                with self.subTest(runtime=runtime, failure=label):
                    result = self.run_broken(runtime, files)
                    self.assertTrue(denied(runtime, result),
                                    f"exit {result.returncode}, stdout {result.stdout!r}, "
                                    f"stderr {result.stderr[-600:]!r}")
                    self.assertIn("failing closed", reason(runtime, result) + result.stderr)


if __name__ == "__main__":
    unittest.main()
