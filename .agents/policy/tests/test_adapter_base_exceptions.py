"""Every adapter fails closed on a SystemExit or KeyboardInterrupt, not only on an Exception.

`policy.evaluate_in_time` hands any error of `evaluate` back to the adapter, a `SystemExit` or
`KeyboardInterrupt` included, and `evaluate` runs the project's own `project_policy.py` (its
import and its `exempt` hook, template ADR 0009). A handler that catches only `Exception` lets
those two through: the process then ends with their status, 0 for `sys.exit()`, and no answer,
which Claude Code, Grok Build, and Neo read as no objection. The same holds for the best-effort
`session_records` import: a failure there must not stop the judging.

Each case runs a copy of the policy directory as a real process, since only a real process
shows the exit status the runtime reads. `docker compose down` is denied by an exemptable
infrastructure rule, so the project's `exempt` hook runs for it.

Run: python3 -m unittest discover -s .agents/policy/tests -v
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

POLICY_DIR = Path(__file__).resolve().parents[1]
COMMAND = "docker compose down"

# What a project_policy.py may do: end the process or interrupt it, at import or in its hook.
FAILURES = {
    "exit 0": "sys.exit(0)",
    "exit 1": "sys.exit(1)",
    "interrupt": "raise KeyboardInterrupt",
}


def at_import(statement):
    return f"import sys\n{statement}\n"


def in_rule(statement):
    return f"import sys\n\n\ndef exempt(rule_id, segment, config):\n    {statement}\n"


def payloads(tmp):
    """The documented payload of each adapter for COMMAND, run in workspace `tmp`."""
    grok = {"hookEventName": "PreToolUse", "sessionId": "s", "cwd": tmp, "workspaceRoot": tmp,
            "toolName": "run_terminal_command", "toolInput": {"command": COMMAND},
            "toolInputTruncated": False}
    return {
        "claude": ("adapter_claude.py",
                   {"tool_name": "Bash", "tool_input": {"command": COMMAND}, "cwd": tmp}),
        "antigravity": ("adapter_agy.py",
                        {"toolCall": {"name": "run_command", "args": {"CommandLine": COMMAND}},
                         "workspacePaths": [tmp]}),
        "neo": ("adapter_neo.py",
                {"tool_name": "run_command", "tool_input": {"command": COMMAND}, "cwd": tmp}),
        "grok": ("adapter_grok.py", grok),
    }


def denied(runtime, result):
    """True when `result` is the runtime's deny (its contract in each adapter's docstring)."""
    try:
        answer = json.loads(result.stdout) if result.stdout.strip() else None
    except ValueError:
        return False
    if runtime == "claude":  # exit 2 blocks; other codes, and exit 0 without output, do not
        return result.returncode == 2
    if runtime == "antigravity":  # the decision is JSON on stdout
        return isinstance(answer, dict) and answer.get("decision") == "deny"
    if runtime == "neo":  # a non-zero exit denies, as does a JSON deny
        return result.returncode != 0 or (isinstance(answer, dict)
                                          and answer.get("decision") == "deny")
    return (result.returncode == 2 and isinstance(answer, dict)  # grok: exit 2, a JSON deny
            and answer.get("decision") == "deny")


class BaseExceptionFailsClosedTest(unittest.TestCase):
    def run_copy(self, files, runtime):
        """Run `runtime`'s adapter from a copy of the policy directory holding `files`."""
        with tempfile.TemporaryDirectory() as tmp:
            copy = Path(tmp) / "policy"
            copy.mkdir()
            for name in ("policy.py", "adapter_claude.py", "adapter_agy.py", "adapter_neo.py",
                         "adapter_grok.py", "verdict_recorder.py", "hook_io.py",
                         "role_binding.py", "session_guard.py"):
                (copy / name).write_text((POLICY_DIR / name).read_text())
            for name, text in files.items():
                (copy / name).write_text(text)
            script, payload = payloads(tmp)[runtime]
            return subprocess.run([sys.executable, str(copy / script)],
                                  input=json.dumps(payload), capture_output=True, text=True,
                                  cwd=tmp, timeout=60, check=False)

    def assert_denied(self, files, runtime):
        result = self.run_copy(files, runtime)
        self.assertTrue(denied(runtime, result),
                        f"{runtime}: exit {result.returncode}, stdout {result.stdout!r}, "
                        f"stderr {result.stderr[-400:]!r}")

    def test_a_project_policy_that_exits_or_is_interrupted_denies(self):
        for runtime in payloads("/tmp"):
            for label, statement in FAILURES.items():
                for where, source in (("at import", at_import), ("in a rule", in_rule)):
                    with self.subTest(runtime=runtime, failure=label, where=where):
                        self.assert_denied({"project_policy.py": source(statement)}, runtime)

    def test_a_records_module_that_exits_does_not_stop_the_judging(self):
        for runtime in payloads("/tmp"):
            for label, statement in FAILURES.items():
                with self.subTest(runtime=runtime, failure=label):
                    self.assert_denied({"session_records.py": at_import(statement)}, runtime)


# What scripts/agent_launch.py sets in a launched role's environment: the role variables and
# the runtime's GIT_EDITOR=false (#1089).
LAUNCHED_SET = {
    "AGENT_ROLE": "reviewer", "AGENT_LAUNCH_ID": "0123456789abcdef",
    "AGENTS_HOOK_ROOT": str(POLICY_DIR.parents[1]), "GIT_EDITOR": "false",
}
# Set in the child run below, so that run does not start another.
LAUNCHED_RUN = "POLICY_TESTS_LAUNCHED_RUN"


@unittest.skipIf(os.environ.get(LAUNCHED_RUN), "the launched-environment run itself")
class LaunchedEnvironmentTest(unittest.TestCase):
    """This module passes inside a role the launcher started as it does outside (#1206)."""

    def test_the_module_passes_in_a_launched_roles_environment(self):
        env = dict(os.environ, **LAUNCHED_SET, **{LAUNCHED_RUN: "1"})
        result = subprocess.run(
            [sys.executable, "-m", "unittest", Path(__file__).stem],
            cwd=Path(__file__).parent, env=env, capture_output=True, text=True, timeout=170)
        self.assertEqual(result.returncode, 0, result.stderr[-4000:])


if __name__ == "__main__":
    unittest.main()
