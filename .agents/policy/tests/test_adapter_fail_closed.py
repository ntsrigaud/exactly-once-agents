"""Every adapter fails closed when its policy cannot be imported or its answer cannot be written.

A policy module that is missing, raises on import, or does not parse (a bad edit, a partial
update) must not end the hook with a traceback and exit 1: Claude Code reads exit 1 as a
non-blocking error, and Grok Build lets a crash through (#646).
Each adapter answers with its runtime's deny instead.

An answer the adapter cannot write (its reader closed the pipe: a `BrokenPipeError`) must not
end the process with exit 1, which Grok Build reads as allow, nor with 120, which Python sets
when it cannot flush stdout at exit: the adapter exits 2, which every runtime here reads as a
deny or an error that blocks.

The Grok adapter adds a note to the policy's deny of a REVIEW-VERDICT post; that note
is read from the decision of the bounded evaluation, never from a second parse of the command
outside policy.EVALUATION_BUDGET (Grok Build lets a call through on the hook's timeout).

Each case runs a copy of the policy directory as a real process, since only a real process shows
the exit status the runtime reads.

Run: python3 -m unittest discover -s .agents/policy/tests -v
"""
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

import policy  # noqa: E402
import policy_isolation  # noqa: E402
import session_records  # noqa: E402
from test_adapter_base_exceptions import denied, payloads  # noqa: E402


def setUpModule():
    # The adapters run in process judge the template's rules, never a project's file (#1314).
    policy_isolation.isolate_project_policy()
    # Each deny or ask is appended to the agent records (#584): the in-process cases judge
    # payloads from this checkout, so point the records at a scratch file (#948).
    records = tempfile.TemporaryDirectory()
    patcher = mock.patch.dict(os.environ, {session_records.ENV_FILE:
                                           str(Path(records.name) / "records.jsonl")})
    patcher.start()
    unittest.addModuleCleanup(records.cleanup)
    unittest.addModuleCleanup(patcher.stop)
    # A launched role's markers make the Grok adapter bind or deny (#1385): these cases judge
    # an unlaunched call, in process and in the copies they run, whatever shell runs them
    # (#1206). The patcher puts the markers back when the module ends.
    for name in ("AGENT_ROLE", "AGENT_LAUNCH_ID"):
        os.environ.pop(name, None)


ADAPTERS = ("policy.py", "adapter_claude.py", "adapter_agy.py", "adapter_neo.py",
            "adapter_grok.py", "verdict_recorder.py", "role_binding.py", "session_guard.py",
            "hook_io.py", "integrity.py")

# A policy.py that cannot be imported or used: None removes it from the copy.
BROKEN_POLICIES = {
    "missing": None,
    "raising on import": "raise RuntimeError('a broken policy')\n",
    "with a syntax error": "def evaluate(:\n",
    "exiting on import": "import sys\nsys.exit(0)\n",
    # One that imports but cannot serve the adapter: a partial update with no `Rule` (#654).
    "without Rule": "x = 1\n",
    "with a raising Rule": "def Rule(*args):\n    raise ValueError('a broken Rule')\n",
}

DENY, ASK, ALLOW = "docker compose down", "gh pr merge 1", "echo hello"


def with_command(payload, command):
    """`payload` (one of payloads()) with its shell command replaced by `command`."""
    payload = json.loads(json.dumps(payload))
    if "toolCall" in payload:
        payload["toolCall"]["args"]["CommandLine"] = command
    elif "toolInput" in payload:
        payload["toolInput"]["command"] = command
    elif "tool_input" in payload:
        payload["tool_input"]["command"] = command
    else:
        payload["command"] = command
    return payload


def run_copy(runtime, files=None, command=None, closed=()):
    """Run `runtime`'s adapter from a copy of the policy directory.

    `files` maps a file name to its text (None removes it); `closed` names the standard streams
    ("stdout", "stderr") whose reader has gone, so a write to them fails with EPIPE.
    """
    with tempfile.TemporaryDirectory() as tmp:
        copy = Path(tmp) / "policy"
        copy.mkdir()
        for name in ADAPTERS:
            (copy / name).write_text((POLICY_DIR / name).read_text())
        for name, text in (files or {}).items():
            if text is None:
                (copy / name).unlink()
            else:
                (copy / name).write_text(text)
        script, payload = payloads(tmp)[runtime]
        if command is not None:
            payload = with_command(payload, command)
        streams, ends = {}, []
        for name in ("stdout", "stderr"):
            if name in closed:
                reader, writer = os.pipe()
                os.close(reader)
                streams[name] = writer
                ends.append(writer)
            else:
                streams[name] = subprocess.PIPE
        try:
            return subprocess.run([sys.executable, str(copy / script)],
                                  input=json.dumps(payload), text=True, cwd=tmp, timeout=60,
                                  check=False, **streams)
        finally:
            for end in ends:
                os.close(end)


class PolicyImportFailsClosedTest(unittest.TestCase):
    def test_a_policy_that_cannot_be_imported_denies(self):
        for runtime in payloads("/tmp"):
            for label, text in BROKEN_POLICIES.items():
                with self.subTest(runtime=runtime, policy=label):
                    result = run_copy(runtime, {"policy.py": text})
                    self.assertTrue(denied(runtime, result),
                                    f"exit {result.returncode}, stdout {result.stdout!r}, "
                                    f"stderr {result.stderr[-400:]!r}")
                    self.assertIn("failing closed", result.stdout + result.stderr)

    def test_a_normal_policy_still_judges(self):
        for runtime in payloads("/tmp"):
            with self.subTest(runtime=runtime):
                self.assertTrue(denied(runtime, run_copy(runtime, command=DENY)))
                result = run_copy(runtime, command=ALLOW)
                self.assertFalse(denied(runtime, result), result.stderr[-400:])
                self.assertNotIn("failing closed", result.stdout + result.stderr)


class UnknownActionDeniesTest(unittest.TestCase):
    """A decision whose action is not allow, ask, or deny (a broken or partially updated policy)
    is answered with the runtime's deny, never with no opinion or an allow (#651)."""

    # Appended to a copy of policy.py: every evaluation returns `action`.
    OVERRIDE = ("\n\ndef evaluate_in_time(*args, **kwargs):\n"
                "    return Decision({action!r}, 'an unknown action')\n")

    def test_an_unknown_action_is_denied(self):
        source = (POLICY_DIR / "policy.py").read_text()
        for runtime in payloads("/tmp"):
            for action in ("maybe", "Allow", "", None):
                with self.subTest(runtime=runtime, action=action):
                    result = run_copy(runtime, {"policy.py": source + self.OVERRIDE.format(
                        action=action)}, command=ALLOW)
                    self.assertTrue(denied(runtime, result),
                                    f"exit {result.returncode}, stdout {result.stdout!r}, "
                                    f"stderr {result.stderr[-400:]!r}")


class UnserialisableReasonTest(unittest.TestCase):
    """Antigravity reads its decision only from JSON on stdout: a reason that cannot be written
    as JSON still ends in a JSON deny, never in exit 2 with no JSON (#651)."""

    class Unprintable:
        def __str__(self):
            raise ValueError("no text")

        __repr__ = __str__

    def answer(self, decision):
        import adapter_agy
        _, payload = payloads(str(POLICY_DIR.parents[1]))["antigravity"]
        out = io.StringIO()
        with mock.patch.object(policy, "evaluate_in_time", return_value=decision), \
                mock.patch.object(adapter_agy, "session_records", None), \
                mock.patch("sys.stdin", io.StringIO(json.dumps(payload))), \
                mock.patch("sys.stdout", out), mock.patch("sys.stderr", io.StringIO()):
            code = adapter_agy.exit_status()
        return code, out.getvalue()

    def test_an_unserialisable_reason_is_a_json_deny(self):
        for action in ("allow", "ask", "deny"):
            for reason in (object(), b"bytes", {1, 2}, self.Unprintable()):
                with self.subTest(action=action, reason=type(reason).__name__):
                    code, out = self.answer(policy.Decision(action, reason))
                    self.assertEqual(code, 0)
                    answer = json.loads(out)
                    self.assertEqual(answer["decision"], "deny")
                    self.assertIn("failing closed", answer["reason"])

    def test_a_text_reason_is_kept(self):
        code, out = self.answer(policy.Decision("ask", "a gate"))
        self.assertEqual((code, json.loads(out)), (0, {"decision": "force_ask",
                                                       "reason": "a gate"}))


class UnwrittenAnswerFailsClosedTest(unittest.TestCase):
    def assert_exits_2(self, runtime, command, closed):
        result = run_copy(runtime, command=command, closed=closed)
        self.assertEqual(result.returncode, 2,
                         f"{runtime}, {command!r}, closed {closed}: exit {result.returncode}")

    def test_an_answer_to_a_closed_stdout_exits_2(self):
        for runtime in payloads("/tmp"):
            for command in (DENY, ASK):
                with self.subTest(runtime=runtime, command=command):
                    self.assert_exits_2(runtime, command, ("stdout",))

    def test_an_explicit_answer_to_allow_that_cannot_be_written_exits_2(self):
        # Antigravity answers "ask" for a command the policy allows.
        self.assert_exits_2("antigravity", ALLOW, ("stdout",))

    def test_a_deny_with_both_streams_closed_exits_2(self):
        for runtime in payloads("/tmp"):
            with self.subTest(runtime=runtime):
                self.assert_exits_2(runtime, DENY, ("stdout", "stderr"))

    def test_with_no_answer_to_write_a_closed_stdout_changes_nothing(self):
        # Claude Code, Neo, and Grok Build answer an allowed command with exit 0 and no output.
        for runtime in ("claude", "neo", "grok"):
            with self.subTest(runtime=runtime):
                result = run_copy(runtime, command=ALLOW, closed=("stdout",))
                self.assertEqual(result.returncode, 0, result.stderr[-400:])

    def test_a_null_device_that_cannot_be_opened_still_exits_2(self):
        # Descriptor exhaustion: the fallback to the null device fails too (#654).
        import adapter_agy
        import adapter_claude
        import adapter_grok
        import adapter_neo
        for module in (adapter_claude, adapter_agy, adapter_neo, adapter_grok):
            with self.subTest(adapter=module.__name__), \
                    mock.patch.object(module, "main", side_effect=BrokenPipeError), \
                    mock.patch("builtins.open", side_effect=OSError(24, "Too many open files")), \
                    mock.patch("sys.stdout", io.StringIO()), mock.patch("sys.stderr", io.StringIO()):
                self.assertEqual(module.exit_status(), 2)
                self.assertIsNone(sys.stdout)
                self.assertIsNone(sys.stderr)


class VerdictNoteInBudgetTest(unittest.TestCase):
    """The verdict note never parses the command a second time, outside the budget."""

    VERDICT = 'gh pr comment 3 --body "REVIEW-VERDICT: APPROVE\nREVIEWED-HEAD: abc1234"'

    def answer(self, module, stdin, decision):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(policy, "evaluate_in_time", return_value=decision), \
                mock.patch.object(policy, "_posts", side_effect=AssertionError("parsed again")), \
                mock.patch("sys.stdin", io.StringIO(stdin)), \
                mock.patch("sys.stdout", out), mock.patch("sys.stderr", err):
            code = module.main()
        return code, out.getvalue()

    def payloads(self):
        import adapter_grok
        payload = payloads(str(POLICY_DIR.parents[1]))
        return {"grok": (adapter_grok, "decision", payload["grok"][1])}

    def test_a_too_complex_deny_is_answered_without_a_second_parse(self):
        too_complex = policy.Decision("deny", policy.TOO_COMPLEX_REASON)
        for runtime, (module, key, payload) in self.payloads().items():
            with self.subTest(runtime=runtime):
                code, out = self.answer(module, json.dumps(with_command(payload, self.VERDICT)),
                                        too_complex)
                self.assertEqual(code, 2)
                answer = json.loads(out)
                self.assertEqual(answer[key], "deny")
                reason = answer.get("reason") or answer.get("user_message")
                self.assertEqual(reason,
                                 f"Blocked by repository policy: {policy.TOO_COMPLEX_REASON}")

    def test_the_verdict_deny_gets_its_note_from_the_decision(self):
        decision = policy.evaluate(self.VERDICT, {})
        self.assertEqual(decision.action, "deny")
        for runtime, (module, key, payload) in self.payloads().items():
            with self.subTest(runtime=runtime):
                code, out = self.answer(module, json.dumps(with_command(payload, self.VERDICT)),
                                        decision)
                answer = json.loads(out)
                reason = answer.get("reason") or answer.get("user_message")
                self.assertTrue(reason.endswith(module.VERDICT_NOTE), reason)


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
