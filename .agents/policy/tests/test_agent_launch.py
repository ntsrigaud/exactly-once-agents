"""Tests for scripts/agent_launch.py, the launcher of role-bound sessions (template ADR 0063).

Each test builds a scratch repository with a bare `origin`, a fake `gh` that serves `gh pr view`,
and a fake `grok` (and `agy`) on PATH that logs its arguments, the prompt file it was given, its
working directory, environment, and the launch record it finds, then exits. No real `grok` or
`agy` runs. The launcher runs as a real process, so its detached supervisor
runs too; every test ends with no process of its own left.

Run: python3 -m unittest discover -s .agents/policy/tests -p 'test_agent_launch.py' -v
"""
import contextlib
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
import uuid
from pathlib import Path
from unittest import mock

from python_fake import write_python_fake
from script_harness import QUIET_GIT, bare_push_target
from tiers import slow

REPO_ROOT = Path(__file__).resolve().parents[3]
LAUNCHER = REPO_ROOT / "scripts" / "agent_launch.py"
POLICY_DIR = REPO_ROOT / ".agents" / "policy"
sys.path.insert(0, str(POLICY_DIR))

import session_guard  # noqa: E402

# The launcher reads /proc to tell whether its supervisor and role still run and to check a pid's
# identity before `stop` signals it; without /proc (macOS) it skips its process guard, and a test
# that starts a launch can neither check liveness nor end what it started (#889).
PROC_ROOT = session_guard.PROC
HAS_PROC = (session_guard.PROC / "self" / "cwd").exists()
NO_PROC = "needs /proc (Linux): the launcher checks liveness and process identity there"
# Without /proc (macOS) the launcher reads the process table through the system `ps` (#1123).
PS = shutil.which("ps", path=os.pathsep.join(("/bin", "/usr/bin")))
NO_PS = "needs the system ps in /bin or /usr/bin"
# Makes every Python process started with it on PYTHONPATH see no /proc: session_guard.PROC, the
# root the launcher reads, points at a missing directory, as on macOS (#1123).
NO_PROC_SITECUSTOMIZE = textwrap.dedent('''\
    import sys
    from pathlib import Path
    sys.path.insert(0, {policy!r})
    import session_guard
    session_guard.PROC = Path({missing!r})
    sys.path.remove({policy!r})
    ''')
# The refusals start no supervisor, so they need no /proc and run everywhere (#906).
REFUSALS = ("test_start_refuses_inside_a_role", "test_start_refuses_a_role_not_in_its_table",
            "test_supervise_refuses_a_launch_outside_its_own_worktree",
            "test_supervise_refuses_a_worktree_that_matches_only_through_a_symlink",
            "test_supervise_refuses_inside_a_role_and_a_role_not_in_its_table",
            "test_start_refuses_outside_the_main_checkout",
            "test_start_refuses_git_location_overrides",
            "test_supervise_refuses_outside_the_main_checkout",
            "test_supervise_refuses_git_location_overrides_and_another_common_dir",
            "test_unknown_or_malformed_ids_are_errors",
            "test_wait_refuses_a_timeout_outside_its_bounds",
            "test_start_refuses_a_missing_identity_file_and_names_it",
            "test_start_refuses_an_unreadable_or_invalid_identity_file",
            "test_start_refuses_an_identity_file_without_a_gh_login",
            "test_supervise_refuses_a_missing_identity_file",
            "test_start_refuses_a_missing_model_when_routing_maps_the_runtime")
# Template-only: the installer never ships it into a project (#886).
MIGRATIONS = REPO_ROOT / "scripts" / "install_migrations.json"
ROLE_VARIABLES = ("AGENT_ROLE", "AGENT_LAUNCH_ID", "AGENTS_HOOK_ROOT")
HEAD = "c" * 40
# #1389: every flag the launcher sends to Grok Build, in order, before the per-launch ones.
# No `-p`: `--prompt-file` starts the headless run by itself (G/14-headless-mode.md:9, :48),
# and grok 2.0.15 refuses the two together (the Lead's live run of 2026-12-14, exit 2:
# "the argument '--single [<PROMPT>]' cannot be used with '--prompt-file <PATH>'").
GROK_FLAGS = ["--trust", "--always-approve", "--output-format", "stream-json",
              "--no-wait-for-background"]
# The Lead's live run of 2026-12-14 (grok 2.0.15, public 1.0.106) of the launcher's command
# without `-p`: exit 0, these stream lines (redacted; the thinking deltas left out).
LIVE_STREAM = "".join(line + "\n" for line in (
    '{"type":"system","subtype":"init","apiKeySource":"login","cwd":"/workspace/repo",'
    '"session_id":"6f1c2a3e-4b5d-4e6f-8a9b-0c1d2e3f4a5b","model":"grok-4.7",'
    '"permissionMode":"default"}',
    '{"type":"user","message":{"role":"user","content":[{"type":"text",'
    '"text":"Say only: ready"}]},"session_id":"6f1c2a3e-4b5d-4e6f-8a9b-0c1d2e3f4a5b"}',
    '{"type":"thinking","subtype":"completed",'
    '"session_id":"6f1c2a3e-4b5d-4e6f-8a9b-0c1d2e3f4a5b","timestamp_ms":1797230657632}',
    '{"type":"assistant","message":{"role":"assistant","content":[{"type":"text",'
    '"text":"ready"}]},"session_id":"6f1c2a3e-4b5d-4e6f-8a9b-0c1d2e3f4a5b"}',
    '{"type":"result","subtype":"success","duration_ms":3560,"duration_api_ms":3560,'
    '"is_error":false,"result":"ready","session_id":"6f1c2a3e-4b5d-4e6f-8a9b-0c1d2e3f4a5b",'
    '"request_id":"cc3bef6b-843f-4762-8e74-34f3fea44276","usage":{"inputTokens":15170,'
    '"outputTokens":28,"cacheReadTokens":1152,"cacheWriteTokens":0,"reasoningTokens":27}}'))
SESSION = "0b6f3c2e-6d1a-4c5e-9a57-2f1d8e4b7c90"
# An agent identity env file (`agent_identity_env`, #1088): shell assignments a launch reads
# without running a shell, so the same file can also be sourced by a shell selector.
IDENTITY_ENV = textwrap.dedent("""\
    # The agent identity
    export GH_CONFIG_DIR=/home/agent/.config/gh-agent
    GIT_AUTHOR_NAME='Agent Bot'
    export GIT_AUTHOR_EMAIL="agent@example.invalid"

    GIT_COMMITTER_NAME='Agent Bot'
    GIT_COMMITTER_EMAIL=agent@example.invalid
    """)
IDENTITY = {"GH_CONFIG_DIR": "/home/agent/.config/gh-agent", "GIT_AUTHOR_NAME": "Agent Bot",
            "GIT_AUTHOR_EMAIL": "agent@example.invalid", "GIT_COMMITTER_NAME": "Agent Bot",
            "GIT_COMMITTER_EMAIL": "agent@example.invalid"}
# The launcher's stop message names the worktree the janitor removes, quoted from
# scripts/agent_launch.py: "Once you are done, `python3 scripts/agents_clean.py --apply`
# removes its worktree {worktree}; with the Claude Code sandbox on, ask the maintainer to run it
# outside Claude Code." It must never be printed for a worktree that is not the launch's own.
STOP_REMOVAL_CLAIM = "`python3 scripts/agents_clean.py --apply` removes its worktree"
# Who runs that cleanup under the sandbox (agent-delivery Section 9, One cleanup path; #1721).
STOP_REMOVAL_SANDBOX = ("; with the Claude Code sandbox on, ask the maintainer to run it "
                        "outside Claude Code.")
BASE_DEFINITION = textwrap.dedent("""\
    ---
    name: reviewer
    description: Reviews one PR.
    ---

    BASE-REVIEWER-BODY: review from the base.
    """)

FAKE_GH = textwrap.dedent('''\
    import json, os, sys
    args = sys.argv[1:]
    if args[:2] == ["pr", "view"]:
        print(json.dumps({"baseRefName": os.environ["FAKE_BASE"],
                          "headRefOid": os.environ["FAKE_HEAD"]}))
        sys.exit(0)
    sys.stderr.write("fake gh: unexpected " + " ".join(args) + "\\n")
    sys.exit(1)
    ''')

# Logs what the launcher gave it, then behaves as FAKE_* asks.
FAKE_AGENT = textwrap.dedent('''\
    import json, os, subprocess, sys, time
    record_path = os.environ["FAKE_RECORD"]
    records = []
    if os.path.exists(record_path):
        records = [json.loads(line) for line in open(record_path) if line.strip()]
    argv = sys.argv[1:]
    prompt = None
    if "--prompt-file" in argv:
        prompt = open(argv[argv.index("--prompt-file") + 1]).read()
    log = {"argv": argv, "prompt": prompt, "cwd": os.getcwd(), "ppid": os.getppid(),
           "pid": os.getpid(),
           "env": {key: os.environ.get(key) for key in
                   ("AGENT_ROLE", "AGENT_LAUNCH_ID", "AGENTS_HOOK_ROOT", "BASH_ENV", "ENV")},
           "updater": os.environ.get("GROK_DISABLE_AUTOUPDATER"),
           "identity": {key: os.environ.get(key) for key in
                        ("GH_CONFIG_DIR", "GH_TOKEN", "GITHUB_TOKEN", "GIT_AUTHOR_NAME",
                         "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL")},
           "records": records}
    with open(os.environ["FAKE_LOG"], "a") as handle:
        handle.write(json.dumps(log) + "\\n")
    if os.environ.get("FAKE_DIRTY"):
        open("dirty.txt", "w").write("x")
    if os.environ.get("FAKE_LINGER"):
        subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL)
    time.sleep(float(os.environ.get("FAKE_SLEEP", "0")))
    # The first line of a Grok stream-json run is `system`/`init` with its `model`.
    print(json.dumps({"type": "system", "subtype": "init",
                      "model": os.environ.get("FAKE_MODEL", "unknown")}))
    if not os.environ.get("FAKE_NO_RESULT"):  # a run that did not finish writes no result
        print(json.dumps({"type": "result", "subtype": "success", "result": "REVIEW DONE"}))
    sys.exit(int(os.environ.get("FAKE_EXIT", "0")))
    ''')

FAKE_AGY = textwrap.dedent('''\
    import json, os, subprocess, sys, time
    record_path = os.environ["FAKE_RECORD"]
    records = []
    if os.path.exists(record_path):
        records = [json.loads(line) for line in open(record_path) if line.strip()]
    log = {"argv": sys.argv[1:], "cwd": os.getcwd(), "ppid": os.getppid(), "pid": os.getpid(),
           "env": {key: os.environ.get(key) for key in
                   ("AGENT_ROLE", "AGENT_LAUNCH_ID", "AGENTS_HOOK_ROOT", "BASH_ENV", "ENV")},
           "identity": {key: os.environ.get(key) for key in
                        ("GH_CONFIG_DIR", "GH_TOKEN", "GITHUB_TOKEN", "GIT_AUTHOR_NAME",
                         "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL")},
           "records": records}
    with open(os.environ["FAKE_LOG"], "a") as handle:
        handle.write(json.dumps(log) + "\\n")
    if os.environ.get("FAKE_DIRTY"):
        open("dirty.txt", "w").write("x")
    if os.environ.get("FAKE_LINGER"):
        subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL)
    time.sleep(float(os.environ.get("FAKE_SLEEP", "0")))
    if os.environ.get("FAKE_MODEL"):  # plain text: nothing the launcher reads a model from
        print(json.dumps({"type": "system", "model": os.environ["FAKE_MODEL"]}))
    print("REVIEW DONE")
    sys.exit(int(os.environ.get("FAKE_EXIT", "0")))
    ''')


def load_launcher():
    spec = importlib.util.spec_from_file_location("agent_launch_under_test", LAUNCHER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def alive(pid):
    try:
        state = (session_guard.PROC / str(pid) / "stat").read_text()
    except OSError:
        return False
    return state[state.rfind(")") + 2:].split()[0] != "Z"


def flatten(suite):
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from flatten(item)
        else:
            yield item


def skip_reason(test):
    """Why `test` skips (its class or its method), or None when it runs."""
    for owner in (type(test), getattr(type(test), test._testMethodName)):
        if getattr(owner, "__unittest_skip__", False):
            return owner.__unittest_skip_why__
    return None


class LauncherUnitTest(unittest.TestCase):
    """The pieces `start` assembles, without a process."""

    def setUp(self):
        self.launcher = load_launcher()

    def test_the_launch_record_path_is_the_policy_constant(self):
        # 49.2's adapter reads the record from the same constant (template ADR 0063, decision 3).
        sys.path.insert(0, str(POLICY_DIR))
        import policy
        self.assertEqual(policy.LAUNCH_RECORD, "agents/launches.jsonl")
        self.assertEqual(self.launcher.LAUNCH_RECORD, policy.LAUNCH_RECORD)

    def test_the_role_environment_sets_the_three_variables_and_drops_bash_env_and_env(self):
        base = {"PATH": "/bin", "BASH_ENV": "/tmp/x", "ENV": "/tmp/y", "HOME": "/h"}
        env = self.launcher.role_environment(base, "reviewer", "ab" * 8, "/main")
        self.assertEqual(env["AGENT_ROLE"], "reviewer")
        self.assertEqual(env["AGENT_LAUNCH_ID"], "ab" * 8)
        self.assertEqual(env["AGENTS_HOOK_ROOT"], "/main")
        self.assertNotIn("BASH_ENV", env)
        self.assertNotIn("ENV", env)
        self.assertEqual(env["PATH"], "/bin")
        self.assertIn("BASH_ENV", base)  # the caller's mapping is left as it was

    def grok(self, runtime="grok", model=None, **extra):
        return self.launcher.role_command(runtime, model, "PROMPT-TEXT",
                                          prompt_file="/state/prompt.md", session_id=SESSION,
                                          **extra)

    def test_the_grok_role_command_pins_every_flag_it_sends(self):
        # #1389 AC1: the documented headless form, the prompt by file and a session id chosen
        # up front; the prompt text itself is never an argument (G/14-headless-mode.md:33).
        self.assertEqual(self.grok(), ["grok", *GROK_FLAGS, "--prompt-file", "/state/prompt.md",
                                       "-s", SESSION])
        self.assertEqual(self.grok(model="grok-4.7", effort="high", max_turns=30), [
            "grok", *GROK_FLAGS, "--prompt-file", "/state/prompt.md", "-s", SESSION,
            "-m", "grok-4.7", "--reasoning-effort", "high", "--max-turns", "30"])
        for command in (self.grok(), self.grok(model="m", effort="low", max_turns=5)):
            self.assertNotIn("PROMPT-TEXT", command)
            for flag in ("--force", "--sandbox", "--model", "--yolo"):
                self.assertNotIn(flag, command)
        # The router's `default` effort is the CLI's own default: no flag is sent for it.
        self.assertNotIn("--reasoning-effort", self.grok(effort="default"))
        self.assertNotIn("--max-turns", self.grok(max_turns=None))

    def test_the_grok_command_never_sends_the_single_switch_with_its_prompt_file(self):
        # grok 2.0.15 exits 2 on `-p` (`--single`) with `--prompt-file` (live run, 2026-12-14);
        # `--prompt-file` alone starts the headless run (G/14-headless-mode.md:9, :48).
        for runtime in ("grok",):
            for extra in ({}, {"model": "grok-4.7", "effort": "high", "max_turns": 2}):
                with self.subTest(runtime=runtime, extra=extra):
                    command = self.grok(runtime, **extra)
                    self.assertIn("--prompt-file", command)
                    for switch in ("-p", "--single", "--print"):
                        self.assertNotIn(switch, command)
        self.assertNotIn("-p", self.launcher.RUNTIME_COMMAND)

    def test_the_live_grok_stream_finished_and_reports_its_model(self):
        # #1389 AC3 on the stream of the Lead's live run of 2026-12-14 (grok 2.0.15).
        self.assertTrue(self.finished(LIVE_STREAM))
        self.assertEqual(self.reported(LIVE_STREAM), "grok-4.7")
        unfinished = "".join(LIVE_STREAM.splitlines(keepends=True)[:-1])
        self.assertFalse(self.finished(unfinished))
        self.assertEqual(self.reported(unfinished), "grok-4.7")

    def test_grok_is_the_default_runtime_and_cursor_is_no_runtime(self):
        # #1389 AC1; #1390 AC2: Sprint 79d removes the `cursor` name, which ran grok.
        self.assertEqual(self.launcher.DEFAULT_RUNTIME, "grok")
        self.assertEqual(self.launcher.RUNTIME_COMMAND[0], "grok")
        start = self.launcher.parser().parse_args(["start", "--role", "reviewer", "--pr", "7",
                                                   "--brief-file", "b"])
        self.assertEqual(start.runtime, "grok")
        with self.assertRaises(self.launcher.LaunchError):
            self.launcher.parser().parse_args(["start", "--role", "reviewer", "--pr", "7",
                                               "--brief-file", "b", "--runtime", "cursor"])
        with self.assertRaises(self.launcher.LaunchError):
            self.launcher.roles_for("cursor")

    def test_the_grok_command_needs_its_prompt_file_and_session_id(self):
        for missing in ({"prompt_file": None}, {"session_id": None}):
            with self.subTest(missing=missing):
                arguments = {"prompt_file": "/state/prompt.md", "session_id": SESSION, **missing}
                with self.assertRaises(self.launcher.LaunchError):
                    self.launcher.role_command("grok", None, "P", **arguments)

    def test_the_grok_environment_turns_the_auto_updater_off(self):
        # #1389 AC1: `GROK_DISABLE_AUTOUPDATER=1`, process scope (G/14-headless-mode.md:937).
        self.assertEqual(self.launcher.runtime_environment("grok"),
                         {"GROK_DISABLE_AUTOUPDATER": "1"})
        self.assertEqual(self.launcher.runtime_environment("agy"), {})

    def test_stop_waits_longer_than_grok_takes_to_stop_its_background_work(self):
        # #1389 AC4: "A harness that sends SIGTERM should wait longer than ... 10 s before it
        # sends SIGKILL" (G/14-headless-mode.md:979).
        self.assertGreater(self.launcher.STOP_GRACE, 10)

    def finished(self, text):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "output.jsonl"
            path.write_text(text, encoding="utf-8")
            return self.launcher.run_finished(path)

    def test_only_a_stream_with_a_success_result_line_finished(self):
        # #1389 AC3: a failed, cancelled, turn-limited, or hook-stopped run writes no `result`
        # line, whatever its exit code (G/14-headless-mode.md:529).
        init = json.dumps({"type": "system", "subtype": "init", "model": "grok-4.7"}) + "\n"
        result = json.dumps({"type": "result", "subtype": "success", "result": "ok"}) + "\n"
        self.assertTrue(self.finished(init + result))
        for text in ("", init, init + "{broken\n", init + json.dumps({"type": "assistant"}) + "\n",
                     init + json.dumps({"type": "result", "subtype": "error"}) + "\n",
                     init + json.dumps(["result"]) + "\n"):
            with self.subTest(text=text):
                self.assertFalse(self.finished(text))
        self.assertFalse(self.launcher.run_finished(Path(tempfile.gettempdir()) / "no-such"))

    def test_the_agy_role_command_prints_with_dangerously_skip_permissions(self):
        self.assertEqual(self.launcher.role_command("agy", None, "P"),
                         ["agy", "--print", "P", "--dangerously-skip-permissions"])
        self.assertEqual(self.launcher.role_command("agy", "m-1", "P"),
                         ["agy", "--model", "m-1", "--print", "P", "--dangerously-skip-permissions"])

    def test_the_prompt_is_the_definition_body_then_the_worktree_and_the_brief(self):
        prompt = self.launcher.build_prompt(BASE_DEFINITION, "Review PR 7.", "/wt/x", "7")
        self.assertTrue(prompt.startswith("BASE-REVIEWER-BODY"))
        self.assertNotIn("description: Reviews", prompt)
        self.assertIn("/wt/x", prompt)
        self.assertIn("#7", prompt)
        self.assertLess(prompt.index("BASE-REVIEWER-BODY"), prompt.index("Review PR 7."))

    def start_waiting(self, reads, poll, monotonic=None, log_text=""):
        """`start` up to its wait loop, in process (#1775): the steps before the loop are stubbed,
        `read_json` returns `reads` in order, the supervisor's `poll()` returns `poll`, and the
        launcher's clock returns `monotonic` when given. The events are ordered by the stubs, so
        no test sleeps. Returns (exit code or the LaunchError raised, the printed output)."""
        with tempfile.TemporaryDirectory() as tmp:
            main = Path(tmp)
            common = main / ".git"
            common.mkdir()
            brief = main / "brief.md"
            brief.write_text("Review PR 7.\n", encoding="utf-8")

            def fake_run(command, cwd, timeout=None, env=None):
                if command[:3] == ["gh", "pr", "view"]:
                    return json.dumps({"baseRefName": "feat/sprint-1-x", "headRefOid": HEAD})
                if command[:2] == ["git", "show"]:
                    return BASE_DEFINITION
                return ""

            def fake_popen(*args, **kwargs):
                kwargs["stdout"].write(log_text)
                kwargs["stdout"].flush()
                supervisor = mock.Mock()
                supervisor.poll.return_value = poll
                return supervisor

            fake_subprocess = mock.Mock(Popen=mock.Mock(side_effect=fake_popen))
            fake_time = mock.Mock(sleep=mock.Mock())
            if monotonic is not None:
                fake_time.monotonic.side_effect = monotonic
            else:
                fake_time.monotonic.return_value = 0.0
            args = self.launcher.parser().parse_args(
                ["start", "--role", "reviewer", "--pr", "7", "--brief-file", str(brief)])
            output = io.StringIO()
            with mock.patch.multiple(
                    self.launcher, refuse_unless_launchable=mock.DEFAULT,
                    launch_checkout=mock.Mock(return_value=(common, main)),
                    launch_identity=mock.DEFAULT, refuse_without_a_routed_model=mock.DEFAULT,
                    run=fake_run, read_json=mock.Mock(side_effect=reads),
                    subprocess=fake_subprocess, time=fake_time), \
                    contextlib.redirect_stdout(output):
                try:
                    result = self.launcher.command_start(args, {})
                except self.launcher.LaunchError as error:
                    result = error
            return result, output.getvalue()

    def test_start_reads_the_status_again_when_the_supervisor_exits_after_its_read(self):
        # #1842 AC1: the supervisor writes its final status and exits between the loop's read of
        # status.json and supervisor.poll(); start reads the status once more and reports it.
        result, output = self.start_waiting(reads=[None, {"state": "done", "exit_code": 0}], poll=0)
        self.assertEqual(result, 0, msg=str(result))
        self.assertIn("LAUNCHED: ", output)
        self.assertIn("reviewer for PR #7 (base feat/sprint-1-x)", output)

    def test_start_reports_a_supervisor_that_ended_before_the_role_with_its_log(self):
        # #1842 AC2: after the second read, a status that is still absent or holds neither a
        # role_pid nor a final state is a supervisor that ended before the role started.
        for second in (None, {"state": "starting"}, {"state": "running", "role_pid": None}):
            with self.subTest(second=second):
                result, output = self.start_waiting(reads=[None, second], poll=1,
                                                    log_text="supervisor: no worktree\n")
                self.assertIsInstance(result, self.launcher.LaunchError)
                self.assertRegex(str(result), r"^the supervisor of [0-9a-f]{16} ended before the "
                                              r"role started: supervisor: no worktree$")
                self.assertNotIn("LAUNCHED:", output)

    def test_start_times_out_when_the_supervisor_neither_exits_nor_starts_the_role(self):
        # #1842 AC3: the clock passes START_TIMEOUT while the supervisor runs and no status is
        # written; the launcher's clock is stubbed, so the test does not wait.
        timeout = self.launcher.START_TIMEOUT
        result, output = self.start_waiting(reads=[None, None], poll=None,
                                            monotonic=[0.0, 0.0, timeout / 2, timeout + 1.0])
        self.assertIsInstance(result, self.launcher.LaunchError)
        self.assertRegex(str(result), rf"^the supervisor of ([0-9a-f]{{16}}) did not start the "
                                      rf"role within {timeout} s; end it with `stop \1`$")
        self.assertNotIn("LAUNCHED:", output)

    def test_agy_print_timeout_in_output_fails_even_at_exit_zero(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "out.txt"
            err = Path(tmp) / "err.txt"
            out.write_text('{"reason": "print_timeout", "prefix": "AGY_ERROR"}\n')
            err.write_text("")
            self.assertTrue(self.launcher.agy_print_timed_out(out, err))

    def test_an_identity_file_reads_shell_assignments_without_running_a_shell(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "identity.env"
            path.write_text(IDENTITY_ENV)
            self.assertEqual(self.launcher.read_identity(path), IDENTITY)

    def test_an_identity_file_refuses_what_a_shell_would_expand_or_run_and_names_the_line(self):
        lines = ("GH_CONFIG_DIR=$HOME/.config/gh", "GH_CONFIG_DIR=~/.config/gh",
                 'GH_CONFIG_DIR="$HOME/gh"', "GIT_AUTHOR_NAME=`whoami`",
                 "GIT_AUTHOR_NAME=Agent Bot", "GH_CONFIG_DIR = /x", "source ~/.agent-env",
                 "1BAD=x", "GIT_AUTHOR_NAME='it''s'")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "identity.env"
            for line in lines:
                with self.subTest(line=line):
                    path.write_text(f"# identity\n{line}\n")
                    with self.assertRaises(self.launcher.LaunchError) as caught:
                        self.launcher.read_identity(path)
                    self.assertIn(str(path), str(caught.exception))
                    self.assertIn("line 2", str(caught.exception))

    def test_an_identity_file_may_not_set_the_role_shell_start_or_git_location_variables(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "identity.env"
            for name in (*ROLE_VARIABLES, "BASH_ENV", "ENV", "GIT_DIR", "GIT_WORK_TREE",
                         "GIT_COMMON_DIR"):
                with self.subTest(name=name):
                    path.write_text(f"GH_CONFIG_DIR=/x\n{name}=/y\n")
                    with self.assertRaises(self.launcher.LaunchError) as caught:
                        self.launcher.read_identity(path)
                    self.assertIn(name, str(caught.exception))

    def test_an_identity_file_that_sets_nothing_is_refused(self):
        # An empty file would leave the caller's identity in place: refused, never a fallback.
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "identity.env"
            path.write_text("# nothing here\n\n")
            with self.assertRaises(self.launcher.LaunchError) as caught:
                self.launcher.read_identity(path)
            self.assertIn(str(path), str(caught.exception))

    def test_an_identity_file_without_a_gh_login_is_refused_and_names_the_setting(self):
        # A file that sets only the git author would leave `gh` on the caller's default login
        # (#1188): GH_CONFIG_DIR or GH_TOKEN must be set, and not to an empty value.
        files = ("GIT_AUTHOR_NAME='Agent Bot'\nGIT_AUTHOR_EMAIL=agent@example.invalid\n",
                 "GH_CONFIG_DIR=\nGIT_AUTHOR_NAME=Agent\n", "GH_TOKEN=''\n",
                 "GITHUB_TOKEN=agent\n")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "identity.env"
            for text in files:
                with self.subTest(text=text):
                    path.write_text(text)
                    with self.assertRaises(self.launcher.LaunchError) as caught:
                        self.launcher.read_identity(path)
                    for term in (str(path), "agent_identity_env", "GH_CONFIG_DIR", "GH_TOKEN"):
                        self.assertIn(term, str(caught.exception))

    def test_a_file_with_only_github_token_is_refused_with_the_reason(self):
        # gh uses GITHUB_TOKEN, so the refusal must not say gh would keep the caller's login: the
        # launcher accepts GH_CONFIG_DIR or GH_TOKEN only, and says so.
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "identity.env"
            path.write_text("GITHUB_TOKEN=agent\nGIT_AUTHOR_NAME=Agent\n")
            with self.assertRaises(self.launcher.LaunchError) as caught:
                self.launcher.read_identity(path)
        message = str(caught.exception)
        self.assertIn("GITHUB_TOKEN", message)
        self.assertIn("not accepted", message)
        self.assertIn("set GH_TOKEN", message)
        self.assertNotIn("keep the caller's login", message)

    def test_an_identity_file_with_either_gh_setting_is_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "identity.env"
            for text, expected in (("GH_CONFIG_DIR=/agent/gh\n", {"GH_CONFIG_DIR": "/agent/gh"}),
                                   ("GH_TOKEN=agent\n", {"GH_TOKEN": "agent"}),
                                   ("GH_CONFIG_DIR=\nGH_TOKEN=agent\n",
                                    {"GH_CONFIG_DIR": "", "GH_TOKEN": "agent"})):
                with self.subTest(text=text):
                    path.write_text(text)
                    self.assertEqual(self.launcher.read_identity(path), expected)

    def test_the_role_environment_carries_the_identity_and_drops_the_callers_tokens(self):
        # gh prefers GH_TOKEN and GITHUB_TOKEN over GH_CONFIG_DIR, so the caller's tokens would
        # keep the caller's identity: a launch with an identity file drops them.
        base = {"PATH": "/bin", "GH_TOKEN": "caller", "GITHUB_TOKEN": "caller",
                "GH_ENTERPRISE_TOKEN": "caller", "GITHUB_ENTERPRISE_TOKEN": "caller",
                "GIT_AUTHOR_NAME": "Maintainer"}
        env = self.launcher.role_environment(base, "reviewer", "ab" * 8, "/main",
                                             identity=IDENTITY)
        for name, value in IDENTITY.items():
            self.assertEqual(env[name], value)
        for name in ("GH_TOKEN", "GITHUB_TOKEN", "GH_ENTERPRISE_TOKEN",
                     "GITHUB_ENTERPRISE_TOKEN"):
            self.assertNotIn(name, env)
        self.assertEqual(env["AGENT_ROLE"], "reviewer")
        # A token the identity file sets itself is the agent's, and stays.
        env = self.launcher.role_environment(base, "reviewer", "ab" * 8, "/main",
                                             identity={"GH_TOKEN": "agent"})
        self.assertEqual(env["GH_TOKEN"], "agent")
        self.assertNotIn("GITHUB_TOKEN", env)

    def test_without_an_identity_the_role_environment_keeps_the_callers_variables(self):
        base = {"PATH": "/bin", "GH_TOKEN": "caller", "GIT_AUTHOR_NAME": "Maintainer"}
        env = self.launcher.role_environment(base, "reviewer", "ab" * 8, "/main")
        self.assertEqual((env["GH_TOKEN"], env["GIT_AUTHOR_NAME"]), ("caller", "Maintainer"))

    def test_a_model_is_required_only_with_routing_on_and_an_entry_for_the_runtime(self):
        # #1175: the config key of the runtime's map when `start` must be given a model, else
        # None. The launcher's `agy` reads the `antigravity` entry, the agent records' name.
        models = {"grok": {"default": "slug-d"}, "antigravity": {"default": "agy-d"}}
        on = {"model_routing": {"enabled": True, "models": models}}
        self.assertEqual(self.launcher.required_model_key(on, "grok"), "grok")
        self.assertEqual(self.launcher.required_model_key(on, "agy"), "antigravity")
        for config in (None, [], {}, {"model_routing": None}, {"model_routing": "on"},
                       {"model_routing": {"enabled": False, "models": models}},
                       {"model_routing": {"models": models}},
                       {"model_routing": {"enabled": "true", "models": models}},
                       {"model_routing": {"enabled": 1, "models": models}},
                       {"model_routing": {"enabled": True}},
                       {"model_routing": {"enabled": True, "models": None}},
                       {"model_routing": {"enabled": True, "models": ["grok", "agy"]}},
                       {"model_routing": {"enabled": True, "models": "grok"}},
                       {"model_routing": {"enabled": True,
                                          "models": {"claude": {"default": "opus"}}}},
                       {"model_routing": {"enabled": True,
                                          "models": {"grok": {}, "antigravity": {}}}},
                       {"model_routing": {"enabled": True,
                                          "models": {"grok": "slug-d", "antigravity": ["x"],
                                                     "agy": {"default": "agy-d"}}}}):
            for runtime in ("grok", "agy"):
                with self.subTest(config=config, runtime=runtime):
                    self.assertIsNone(self.launcher.required_model_key(config, runtime))

    def test_the_launcher_and_the_router_alias_the_same_runtime_names(self):
        # The launcher's `agy` and the router's `agy` both read the `antigravity` entry of
        # model_routing.models. Neither script imports the other (the router pulls the merge
        # and review helpers in), so the two constants are compared here.
        sys.path.insert(0, str(REPO_ROOT / "scripts"))
        try:
            import model_route
        finally:
            sys.path.remove(str(REPO_ROOT / "scripts"))
        self.assertEqual(self.launcher.MODEL_MAP_KEYS, model_route.RUNTIME_ALIASES)

    def reported(self, text, runtime="grok"):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "output.jsonl"
            path.write_text(text, encoding="utf-8")
            return self.launcher.reported_model(path, runtime)

    def test_the_reported_model_is_the_model_of_the_init_line(self):
        # #1389 AC3: Grok's `system`/`init` line carries `model` (G/14-headless-mode.md:513);
        # no other event is read for one.
        events = [{"type": "system", "subtype": "init", "model": " ran-on-a "},
                  {"type": "assistant", "message": {"model": "nested-is-not-read"}},
                  {"type": "system", "model": "not-the-init-line"},
                  {"type": "result", "subtype": "success", "result": "model: in-text"}]
        text = "".join(json.dumps(event) + "\n" for event in events)
        self.assertEqual(self.reported(text), "ran-on-a")
        self.assertEqual(self.reported("not json\n" + text + "{broken\n"), "ran-on-a")

    def test_the_literal_unknown_is_no_model(self):
        # #1389 AC3: `model` is `unknown` "when no model is known" (G/14-headless-mode.md:513).
        for value in ("unknown", " unknown ", "UNKNOWN"):
            with self.subTest(value=value):
                text = json.dumps({"type": "system", "subtype": "init", "model": value}) + "\n"
                self.assertIsNone(self.reported(text))

    def test_an_output_that_reports_no_model_gives_none(self):
        result = json.dumps({"type": "result", "subtype": "success", "result": "REVIEW DONE"})
        init = {"type": "system", "subtype": "init"}
        for text in ("", result + "\n", "[\"model\", \"x\"]\n", "\"model\"\n",
                     json.dumps({**init, "model": ["x"]}) + "\n",
                     json.dumps({**init, "model": "  "}) + "\n",
                     json.dumps({**init, "model": None}) + "\n",
                     json.dumps({"type": "system", "model": "no-subtype"}) + "\n"):
            with self.subTest(text=text):
                self.assertIsNone(self.reported(text))
        missing = Path(tempfile.gettempdir()) / "no-such-launch-output.jsonl"
        self.assertIsNone(self.launcher.reported_model(missing, "grok"))

    def test_plain_text_output_is_never_read_for_a_model(self):
        # agy prints plain text: a line that looks like an event is still the role's prose.
        text = json.dumps({"type": "system", "model": "ran-on-a"}) + "\nREVIEW DONE\n"
        self.assertIsNone(self.reported(text, runtime="agy"))

    def test_a_reported_model_is_bounded(self):
        text = json.dumps({"type": "system", "subtype": "init", "model": "m" * 5000}) + "\n"
        self.assertEqual(self.reported(text), "m" * self.launcher.MODEL_CHARS)

    def test_only_a_well_formed_launch_id_names_a_launch(self):
        for text in ("../etc", "ABCDEF0123456789", "abc", "0123456789abcdef0"):
            with self.subTest(text=text):
                self.assertIsNone(self.launcher.ID_PATTERN.fullmatch(text))
        self.assertIsNotNone(self.launcher.ID_PATTERN.fullmatch("0123456789abcdef"))


class LauncherHarness(unittest.TestCase):
    """A scratch repository and the launcher run as a real process; holds no tests."""

    MODELS_KEY = "grok"  # the runtime's key in model_routing.models (#1175, #1389)
    MODEL_FLAG = "-m"  # how the runtime is given a model (G/14-headless-mode.md:49)
    REPORTS_MODEL = True  # the stand-in's stream-json output can name its model (#1173)
    SYMLINKED_ROOT = False  # True: every path the test names goes through a symlink (#1349)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        if self.SYMLINKED_ROOT:
            (root / "real-root").mkdir()
            (root / "linked-root").symlink_to(root / "real-root", target_is_directory=True)
            root = root / "linked-root"
        self.bin = root / "bin"
        self.bin.mkdir()
        write_python_fake(self.bin / "gh", FAKE_GH)
        write_python_fake(self.bin / "grok", FAKE_AGENT)
        self.env = {key: value for key, value in os.environ.items()
                    if key not in ROLE_VARIABLES}
        self.env.update(QUIET_GIT)
        self.env.update(PATH=f"{self.bin}{os.pathsep}{os.environ['PATH']}",
                        GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.invalid",
                        GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.invalid",
                        FAKE_BASE="feat/sprint-1-x", FAKE_HEAD=HEAD,
                        FAKE_LOG=str(root / "agent.log"), BASH_ENV=str(root / "bashenv"),
                        ENV=str(root / "env"))
        origin = bare_push_target(root / "origin.git", env=self.env)
        self.main = root / "main"
        self.git("init", "-q", "-b", "feat/sprint-1-x", str(self.main), cwd=root)
        (self.main / ".claude" / "agents").mkdir(parents=True)
        (self.main / ".claude" / "agents" / "reviewer.md").write_text(BASE_DEFINITION)
        (self.main / ".gitignore").write_text(".agents/worktrees/\n")
        self.git("add", ".claude/agents/reviewer.md", ".gitignore")
        self.git("commit", "-q", "-m", "base")
        self.git("remote", "add", "origin", str(origin))
        self.git("push", "-q", "origin", "feat/sprint-1-x")
        # The checkout's own copy differs from the base: the prompt must come from origin.
        (self.main / ".claude" / "agents" / "reviewer.md").write_text(
            "---\nname: reviewer\n---\nLOCAL-BODY\n")
        self.common = self.main / ".git"
        self.env["FAKE_RECORD"] = str(self.common / "agents" / "launches.jsonl")
        self.brief = root / "brief.md"
        self.brief.write_text("BRIEF-TEXT: review PR 7.\n")
        self.launched = []
        self.addCleanup(self.cleanup)

    def cleanup(self):
        for launch_id in self.launched:
            self.launch("stop", launch_id)
        for launch_id in self.launched:
            status = self.status_file(launch_id)
            for key in ("launcher_pid", "role_pid"):
                pid = status.get(key)
                if pid:
                    self.assertFalse(alive(pid), f"{key} {pid} still runs")
        self.temp.cleanup()

    def git(self, *args, cwd=None):
        return subprocess.run(["git", *args], cwd=cwd or self.main, env=self.env,
                              check=True, capture_output=True, text=True, timeout=30).stdout

    def config(self, **values):
        (self.main / ".agents").mkdir(exist_ok=True)
        (self.main / ".agents" / "config.json").write_text(json.dumps(values))

    def launch(self, *args, env=None, cwd=None):
        return subprocess.run([sys.executable, str(LAUNCHER), *args], cwd=cwd or self.main,
                              env=env or self.env, capture_output=True, text=True, timeout=120)

    def start(self, *extra, env=None, cwd=None):
        result = self.launch("start", "--role", "reviewer", "--pr", "7",
                             "--brief-file", str(self.brief), *extra, env=env, cwd=cwd)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        launch_id = re.search(r"\b([0-9a-f]{16})\b", result.stdout).group(1)
        self.launched.append(launch_id)
        return launch_id

    def records(self):
        path = self.common / "agents" / "launches.jsonl"
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]

    def agent_log(self):
        path = Path(self.env["FAKE_LOG"])
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def status_file(self, launch_id):
        path = self.common / "agents" / "launches" / launch_id / "status.json"
        return json.loads(path.read_text()) if path.exists() else {}

    def wait(self, launch_id, timeout="60"):
        return self.launch("wait", launch_id, "--timeout", timeout)

    def assert_names(self, path, text):
        """`text` names `path` as the test spells it or resolved: git gives the launcher the main
        checkout resolved on Linux, and may give it as spelled on macOS (#1349)."""
        spellings = (str(path), os.path.realpath(path))
        self.assertTrue(any(spelling in text for spelling in spellings), (spellings, text))

    def linked_worktree(self, relative):
        """A linked worktree of the main checkout at `relative`, detached at HEAD."""
        path = self.main / relative
        self.git("worktree", "add", "-q", "--detach", str(path), "HEAD")
        return path

    def start_args(self):
        return ("start", "--role", "reviewer", "--pr", "7", "--brief-file", str(self.brief))

    def supervise_state(self, role="reviewer", launch_id="fedcba9876543210", worktree=None):
        """A hand-written launch the hidden `supervise` command would start, in a worktree
        registered where `start` creates it unless `worktree` names another path."""
        if worktree is None:
            worktree = self.main / ".agents" / "worktrees" / launch_id
            self.git("worktree", "add", "-q", "--detach", str(worktree), "HEAD")
        state = self.common / "agents" / "launches" / launch_id
        state.mkdir(parents=True)
        (state / "prompt.md").write_text("P")
        (state / "launch.json").write_text(json.dumps({
            "id": launch_id, "role": role, "pr": 7, "base": "feat/sprint-1-x",
            "head_at_start": HEAD, "worktree": str(worktree), "model": None,
            "hook_root": str(self.main)}))
        return launch_id


class LauncherRefusalTest(LauncherHarness):
    """Refusals that start no supervisor: they need no /proc and run everywhere (#906)."""

    def test_start_refuses_inside_a_role(self):
        for variable in ("AGENT_ROLE", "AGENT_LAUNCH_ID"):
            with self.subTest(variable=variable):
                result = self.launch("start", "--role", "reviewer", "--pr", "7", "--brief-file",
                                     str(self.brief), env={**self.env, variable: "reviewer"})
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("role", result.stderr)
                self.assertEqual(self.records(), [])
                self.assertFalse((self.main / ".agents" / "worktrees").exists())
                self.assertEqual(self.agent_log(), [])

    def test_start_refuses_a_role_not_in_its_table(self):
        result = self.launch("start", "--role", "implementer", "--pr", "7",
                             "--brief-file", str(self.brief))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("implementer", result.stderr)
        self.assertEqual(self.records(), [])

    def test_start_refuses_outside_the_main_checkout(self):
        # A subagent's worktree, a launched role's worktree, a directory inside one, and a symlink
        # to one: `start` refuses from each (exit 3), names the checkout, and records, creates,
        # and starts nothing (#943). No role variable is needed for the refusal.
        subagent = self.linked_worktree(".claude/worktrees/agent-0123")
        launched = self.linked_worktree(".agents/worktrees/0123456789abcdef")
        (subagent / "nested").mkdir()
        link = Path(self.temp.name) / "link-to-worktree"
        link.symlink_to(subagent, target_is_directory=True)
        for cwd, checkout in ((subagent, subagent), (launched, launched),
                              (subagent / "nested", subagent), (link, subagent)):
            with self.subTest(cwd=str(cwd)):
                result = self.launch(*self.start_args(), cwd=cwd)
                self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
                self.assertIn("main checkout", result.stderr)
                self.assertIn(os.path.realpath(checkout), result.stderr)
                self.assertEqual(self.records(), [])
                self.assertEqual(self.agent_log(), [])
                self.assertEqual(os.listdir(self.main / ".agents" / "worktrees"),
                                 ["0123456789abcdef"])
                self.assertFalse((self.common / "agents" / "launches").exists())

    def test_start_refuses_git_location_overrides(self):
        # GIT_DIR, GIT_WORK_TREE, or GIT_COMMON_DIR would make git describe another checkout than
        # the current directory's, so `start` refuses while one is set, from the main checkout
        # too, rather than ignore it (#943).
        worktree = self.linked_worktree(".claude/worktrees/agent-0456")
        cases = [("GIT_DIR", str(self.common), worktree), ("GIT_DIR", str(self.common), self.main),
                 ("GIT_WORK_TREE", str(self.main), worktree),
                 ("GIT_COMMON_DIR", str(self.common), worktree)]
        for variable, value, cwd in cases:
            with self.subTest(variable=variable, cwd=str(cwd)):
                result = self.launch(*self.start_args(), cwd=cwd,
                                     env={**self.env, variable: value})
                self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
                self.assertIn(variable, result.stderr)
                self.assertEqual(self.records(), [])
                self.assertEqual(self.agent_log(), [])
                self.assertFalse((self.main / ".agents" / "worktrees").exists())

    def test_supervise_refuses_a_launch_outside_its_own_worktree(self):
        # A launch.json naming the main checkout, or a symlink to it, as its worktree never runs
        # a role, a guard, or a gate there, and records nothing.
        link = self.main / ".agents" / "worktrees" / "00000000000000b1"
        link.parent.mkdir(parents=True)
        link.symlink_to(self.main, target_is_directory=True)
        for launch_id, worktree in (("00000000000000b0", self.main),
                                    ("00000000000000b1", link)):
            with self.subTest(worktree=str(worktree)):
                self.supervise_state(launch_id=launch_id, worktree=worktree)
                result = self.launch("supervise", launch_id, "--common", str(self.common))
                self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
                self.assertIn("worktree", result.stderr)
                self.assertEqual(self.records(), [])
                self.assertEqual(self.agent_log(), [])

    def test_supervise_refuses_a_worktree_that_matches_only_through_a_symlink(self):
        # Only the main checkout's part of the named path is resolved (#1349): a path that
        # reaches a registered worktree, or the launch's own, through any other symlink, or
        # through `..`, is still refused, so resolving never widens what the launcher accepts.
        elsewhere = Path(self.temp.name) / "elsewhere"
        alias = Path(self.temp.name) / "alias-of-elsewhere"
        alias.symlink_to(elsewhere, target_is_directory=True)
        self.git("worktree", "add", "-q", "--detach",
                 str(elsewhere / ".agents" / "worktrees" / "00000000000000c1"), "HEAD")
        other = self.linked_worktree(".claude/worktrees/agent-c2")
        worktrees = self.main / ".agents" / "worktrees"
        worktrees.mkdir(parents=True)
        (worktrees / "00000000000000c2").symlink_to(other, target_is_directory=True)
        for launch_id in ("00000000000000c3", "00000000000000c4"):
            self.git("worktree", "add", "-q", "--detach", str(worktrees / launch_id), "HEAD")
        (self.main / "agents-alias").symlink_to(self.main / ".agents", target_is_directory=True)
        cases = {
            "another checkout through a symlink": (
                "00000000000000c1", alias / ".agents" / "worktrees" / "00000000000000c1"),
            "a symlink in place of the id": (
                "00000000000000c2", worktrees / "00000000000000c2"),
            "a path through ..": (
                "00000000000000c3", worktrees / "00000000000000c4" / ".." / "00000000000000c3"),
            "a symlink in place of .agents": (
                "00000000000000c4", self.main / "agents-alias" / "worktrees" / "00000000000000c4")}
        for name, (launch_id, worktree) in cases.items():
            with self.subTest(name):
                self.supervise_state(launch_id=launch_id, worktree=worktree)
                result = self.launch("supervise", launch_id, "--common", str(self.common))
                self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
                self.assertIn("own worktree", result.stderr)
                self.assertEqual(self.records(), [])
                self.assertEqual(self.agent_log(), [])

    def test_supervise_refuses_inside_a_role_and_a_role_not_in_its_table(self):
        cases = [("reviewer", {"AGENT_ROLE": "reviewer"}),
                 ("reviewer", {"AGENT_LAUNCH_ID": "ab" * 8}), ("implementer", {})]
        for number, (role, extra) in enumerate(cases):
            with self.subTest(role=role, extra=extra):
                launch_id = self.supervise_state(role, f"{number:016x}")
                result = self.launch("supervise", launch_id, "--common", str(self.common),
                                     env={**self.env, **extra})
                self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
                self.assertEqual(self.records(), [])
                self.assertEqual(self.agent_log(), [])

    def test_supervise_refuses_outside_the_main_checkout(self):
        # A hand-written launch that `supervise` would otherwise start: from a subagent's
        # worktree, the launch's own worktree, a directory inside a worktree, a symlink to one,
        # or the launch's state directory inside `.git`, `supervise` refuses (exit 3) before it
        # records or starts anything, with or without a role in its environment (#943).
        launch_id = self.supervise_state()
        launched = self.main / ".agents" / "worktrees" / launch_id
        subagent = self.linked_worktree(".claude/worktrees/agent-0789")
        (subagent / "nested").mkdir()
        link = Path(self.temp.name) / "link-to-worktree"
        link.symlink_to(subagent, target_is_directory=True)
        state = self.common / "agents" / "launches" / launch_id
        cases = [(subagent, {}, "main checkout"), (launched, {}, "main checkout"),
                 (subagent / "nested", {}, "main checkout"), (link, {}, "main checkout"),
                 (state, {}, "main checkout"), (subagent, {"AGENT_ROLE": "implementer"}, "role")]
        for cwd, extra, reason in cases:
            with self.subTest(cwd=str(cwd), extra=extra):
                result = self.launch("supervise", launch_id, "--common", str(self.common),
                                     cwd=cwd, env={**self.env, **extra})
                self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
                self.assertIn(reason, result.stderr)
                self.assertEqual(self.records(), [])
                self.assertEqual(self.agent_log(), [])
                self.assertFalse((state / "status.json").exists())

    def test_supervise_refuses_git_location_overrides_and_another_common_dir(self):
        # From the main checkout too: a git location override, or a --common that is not the
        # common directory of the checkout `supervise` runs from, refuses (#943).
        launch_id = self.supervise_state()
        other = Path(self.temp.name) / "other"
        self.git("init", "-q", str(other), cwd=self.temp.name)
        cases = [({"GIT_DIR": str(self.common)}, str(self.common), "GIT_DIR"),
                 ({"GIT_WORK_TREE": str(self.main)}, str(self.common), "GIT_WORK_TREE"),
                 ({"GIT_COMMON_DIR": str(self.common)}, str(self.common), "GIT_COMMON_DIR"),
                 ({}, str(other / ".git"), "--common")]
        for extra, common, reason in cases:
            with self.subTest(extra=extra, common=common):
                result = self.launch("supervise", launch_id, "--common", common,
                                     env={**self.env, **extra})
                self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
                self.assertIn(reason, result.stderr)
                self.assertEqual(self.records(), [])
                self.assertEqual(self.agent_log(), [])

    def test_unknown_or_malformed_ids_are_errors(self):
        for launch_id in ("0123456789abcdef", "../../x"):
            for command in (("wait", launch_id, "--timeout", "1"), ("status", launch_id),
                            ("stop", launch_id)):
                with self.subTest(command=command):
                    result = self.launch(*command)
                    self.assertEqual(result.returncode, 3, result.stdout + result.stderr)

    def test_wait_refuses_a_timeout_outside_its_bounds(self):
        result = self.launch("wait", "0123456789abcdef", "--timeout", "100000")
        self.assertEqual(result.returncode, 3)

    def assert_nothing_launched(self):
        self.assertEqual(self.records(), [])
        self.assertFalse((self.main / ".agents" / "worktrees").exists())
        self.assertEqual(self.agent_log(), [])

    def test_start_refuses_a_missing_identity_file_and_names_it(self):
        # Both a path relative to the main checkout and an absolute one: never the caller's
        # identity in their place (#1088).
        missing = Path(self.temp.name) / "no-such-identity.env"
        for value, named in (("agent-identity.env", str(self.main / "agent-identity.env")),
                             (str(missing), str(missing))):
            with self.subTest(value=value):
                self.config(agent_identity_env=value)
                result = self.launch(*self.start_args())
                self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
                self.assert_names(named, result.stderr)
                self.assertIn("agent_identity_env", result.stderr)
                self.assert_nothing_launched()

    def test_start_refuses_an_unreadable_or_invalid_identity_file(self):
        directory = Path(self.temp.name) / "identity-dir"
        directory.mkdir()
        empty = Path(self.temp.name) / "empty.env"
        empty.write_text("")
        for value in (str(directory), str(empty), "", 7, ["identity.env"]):
            with self.subTest(value=value):
                self.config(agent_identity_env=value)
                result = self.launch(*self.start_args())
                self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
                self.assertIn("agent_identity_env", result.stderr)
                if isinstance(value, str) and value:
                    self.assertIn(value, result.stderr)
                self.assert_nothing_launched()

    def test_start_refuses_an_identity_file_without_a_gh_login(self):
        # Only the git author: `gh` would stay on the caller's login, so nothing starts (#1188).
        identity = Path(self.temp.name) / "author-only.env"
        identity.write_text("GIT_AUTHOR_NAME=Agent\nGIT_AUTHOR_EMAIL=agent@example.invalid\n")
        self.config(agent_identity_env=str(identity))
        result = self.launch(*self.start_args())
        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
        for term in (str(identity), "agent_identity_env", "GH_CONFIG_DIR", "GH_TOKEN"):
            self.assertIn(term, result.stderr)
        self.assert_nothing_launched()

    def test_start_refuses_a_missing_model_when_routing_maps_the_runtime(self):
        # #1175: with model_routing on and an entry for the runtime in model_routing.models, a
        # role never starts on the session's model by omission.
        self.config(model_routing={"enabled": True,
                                   "models": {self.MODELS_KEY: {"default": "slug-d"}}})
        for extra in ((), ("--model", ""), ("--model", "  ")):
            with self.subTest(extra=extra):
                result = self.launch(*self.start_args(), *extra)
                self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
                self.assertIn("--model", result.stderr)
                self.assertIn(f"model_routing.models.{self.MODELS_KEY}", result.stderr)
                self.assertIn("scripts/model_route.py", result.stderr)
                self.assert_nothing_launched()

    def test_supervise_refuses_a_missing_identity_file(self):
        # The file is read again where the role's environment is built: removed after `start`
        # checked it, the launch still never runs under the caller's identity.
        launch_id = self.supervise_state()
        missing = Path(self.temp.name) / "removed-identity.env"
        self.config(agent_identity_env=str(missing))
        result = self.launch("supervise", launch_id, "--common", str(self.common))
        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
        self.assertIn(str(missing), result.stderr)
        self.assertEqual(self.records(), [])
        self.assertEqual(self.agent_log(), [])


# The launched-role tests start real supervisors and roles: the slow tier (#1617). The tier is
# the outer decorator, so outside it the tier is the reason on every host.
@slow
@unittest.skipUnless(HAS_PROC, NO_PROC)
class LauncherProcessTest(LauncherHarness):
    """start, wait, status, and stop as real processes in a scratch repository."""

    def test_a_launch_records_before_the_role_starts_and_binds_its_environment(self):
        launch_id = self.start("--model", "slug-1")
        self.assertEqual(self.wait(launch_id).returncode, 0)
        [record] = self.records()
        # #1173 AC2 adds the requested model and the runtime to the record.
        self.assertEqual(set(record), {"id", "role", "pr", "base", "head_at_start", "worktree",
                                       "launcher_pid", "time", "model", "runtime"})
        self.assertEqual((record["id"], record["role"], record["pr"], record["base"],
                          record["head_at_start"]),
                         (launch_id, "reviewer", 7, "feat/sprint-1-x", HEAD))
        [log] = self.agent_log()
        # The record was on disk when the role started, and its launcher is the role's parent.
        self.assertEqual(log["records"], [record])
        self.assertEqual(log["ppid"], record["launcher_pid"])
        self.assertEqual(log["env"], {"AGENT_ROLE": "reviewer", "AGENT_LAUNCH_ID": launch_id,
                                      "AGENTS_HOOK_ROOT": str(self.main.resolve()),
                                      "BASH_ENV": None, "ENV": None})
        worktree = self.main.resolve() / ".agents" / "worktrees" / launch_id
        self.assertEqual(record["worktree"], str(worktree))
        self.assertEqual(Path(log["cwd"]).resolve(), worktree)
        # #1389 AC1: the documented grok command, the prompt by file, a session id, the model.
        state = self.common / "agents" / "launches" / launch_id
        session = self.status_file(launch_id)["session_id"]
        self.assertEqual(log["argv"], [*GROK_FLAGS, "--prompt-file", str(state / "prompt.md"),
                                       "-s", session, "-m", "slug-1"])
        self.assertEqual(str(uuid.UUID(session)), session)
        self.assertEqual(log["updater"], "1")
        prompt = log["prompt"]
        self.assertTrue(prompt.startswith("BASE-REVIEWER-BODY"))
        self.assertNotIn("LOCAL-BODY", prompt)
        self.assertIn("BRIEF-TEXT", prompt)
        self.assertIn(str(worktree), prompt)
        # Checked out detached at the base tip.
        self.assertEqual(self.git("rev-parse", "HEAD", cwd=worktree),
                         self.git("rev-parse", "origin/feat/sprint-1-x"))
        detached = subprocess.run(["git", "symbolic-ref", "-q", "HEAD"], cwd=worktree,
                                  env=self.env, capture_output=True, timeout=30)
        self.assertEqual(detached.returncode, 1)

    def test_with_routing_off_or_no_entry_a_launch_without_a_model_proceeds_as_before(self):
        # #1175: the model is required only with routing on and an entry for the runtime.
        # Everything else launches as on the sprint base: no `--model` reaches the role.
        entry = {self.MODELS_KEY: {"default": "slug-d"}}
        for routing in (None, {"enabled": False, "models": entry}, {"enabled": True},
                        {"enabled": True, "models": {"claude": {"default": "opus"}}},
                        {"enabled": True, "models": [self.MODELS_KEY]}):
            with self.subTest(routing=routing):
                if routing is not None:
                    self.config(model_routing=routing)
                Path(self.env["FAKE_LOG"]).unlink(missing_ok=True)
                launch_id = self.start()
                self.assertEqual(self.wait(launch_id).returncode, 0)
                [log] = self.agent_log()
                self.assertNotIn(self.MODEL_FLAG, log["argv"])
                self.assertEqual(self.status_file(launch_id)["state"], "done")

    def test_with_routing_on_a_launch_with_its_model_starts_the_role_on_it(self):
        self.config(model_routing={"enabled": True,
                                   "models": {self.MODELS_KEY: {"default": "slug-d"}}})
        launch_id = self.start("--model", "slug-d")
        self.assertEqual(self.wait(launch_id).returncode, 0)
        [log] = self.agent_log()
        index = log["argv"].index(self.MODEL_FLAG)
        self.assertEqual(log["argv"][index + 1], "slug-d")

    def test_a_launch_with_an_identity_file_runs_the_role_under_that_identity(self):
        # agent_identity_env names a file relative to the main checkout; the caller's tokens and
        # git author are replaced, never kept beside it (#1088).
        (self.main / "agent-identity.env").write_text(IDENTITY_ENV)
        self.config(agent_identity_env="agent-identity.env")
        launch_id = self.start(env={**self.env, "GH_TOKEN": "maintainer",
                                    "GITHUB_TOKEN": "maintainer", "GH_CONFIG_DIR": "/caller"})
        self.assertEqual(self.wait(launch_id).returncode, 0)
        [log] = self.agent_log()
        self.assertEqual(log["identity"], {**IDENTITY, "GH_TOKEN": None, "GITHUB_TOKEN": None})
        self.assertEqual(log["env"]["AGENT_ROLE"], "reviewer")

    def test_without_the_identity_key_a_launch_keeps_the_callers_environment(self):
        # Unset (absent or null), launches behave as before: the caller's variables pass through.
        caller = {"GH_TOKEN": "maintainer", "GITHUB_TOKEN": None, "GH_CONFIG_DIR": "/caller",
                  "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
                  "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}
        env = {key: value for key, value in self.env.items() if key != "GITHUB_TOKEN"}
        env.update(GH_TOKEN="maintainer", GH_CONFIG_DIR="/caller")
        for null_key in (False, True):
            with self.subTest(null_key=null_key):
                if null_key:
                    self.config(agent_identity_env=None)
                Path(self.env["FAKE_LOG"]).unlink(missing_ok=True)
                launch_id = self.start(env=env)
                self.assertEqual(self.wait(launch_id).returncode, 0)
                [log] = self.agent_log()
                self.assertEqual(log["identity"], caller)

    def test_a_start_from_the_main_checkout_through_a_symlink_or_a_subdirectory_launches(self):
        # The main checkout is judged by real paths: a symlink to it and a directory inside it
        # are the main checkout, and the launch's worktree is under the resolved one (#943).
        (self.main / "nested").mkdir()
        link = Path(self.temp.name) / "link-to-main"
        link.symlink_to(self.main, target_is_directory=True)
        for cwd in (link, self.main / "nested"):
            with self.subTest(cwd=str(cwd)):
                launch_id = self.start(cwd=cwd)
                self.assertEqual(self.wait(launch_id).returncode, 0)
                record = [entry for entry in self.records() if entry["id"] == launch_id][0]
                self.assertEqual(record["worktree"], os.path.join(
                    os.path.realpath(self.main), ".agents", "worktrees", launch_id))

    def test_the_launch_record_holds_the_requested_model_and_the_runtime(self):
        # #1173 AC2: the record names the model `start` was given (null without one) and the
        # runtime by its agent-records name, the key of its map in model_routing.models.
        with_model = self.start("--model", "slug-1")
        without = self.start()
        for launch_id in (with_model, without):
            self.assertEqual(self.wait(launch_id).returncode, 0)
        records = {record["id"]: record for record in self.records()}
        self.assertEqual((records[with_model]["model"], records[with_model]["runtime"]),
                         ("slug-1", self.MODELS_KEY))
        self.assertEqual((records[without]["model"], records[without]["runtime"]),
                         (None, self.MODELS_KEY))

    def test_the_status_holds_the_requested_model_and_the_one_the_role_reported(self):
        # #1173 AC2: the launch record is written before the role starts, so the model the
        # role's output reports is kept in the launch's status, next to the requested one.
        launch_id = self.start("--model", "slug-1", env={**self.env, "FAKE_MODEL": "ran-on-x"})
        self.assertEqual(self.wait(launch_id).returncode, 0)
        status = self.status_file(launch_id)
        self.assertEqual((status["state"], status["model_requested"], status["model_reported"]),
                         ("done", "slug-1", "ran-on-x" if self.REPORTS_MODEL else None))
        shown = json.loads(self.launch("status", launch_id).stdout)
        self.assertEqual(shown["record"]["model"], "slug-1")
        self.assertEqual(shown["status"]["model_reported"], status["model_reported"])

    def test_a_role_that_reports_no_model_leaves_the_reported_model_unknown(self):
        launch_id = self.start()
        self.assertEqual(self.wait(launch_id).returncode, 0)
        status = self.status_file(launch_id)
        self.assertEqual((status["state"], status["result"]), ("done", "REVIEW DONE"))
        self.assertEqual((status["model_requested"], status["model_reported"]), (None, None))

    def test_wait_returns_0_and_status_records_the_checks_for_a_clean_run(self):
        launch_id = self.start()
        result = self.wait(launch_id)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("DONE", result.stdout)
        status = self.status_file(launch_id)
        self.assertEqual(status["state"], "done")
        self.assertEqual(status["exit_code"], 0)
        self.assertEqual(status["guard"], [])
        self.assertEqual(status["gate"]["code"], 0)
        self.assertEqual(status["result"], "REVIEW DONE")
        shown = self.launch("status", launch_id)
        self.assertEqual(shown.returncode, 0)
        self.assertEqual(json.loads(shown.stdout)["status"]["state"], "done")

    def test_wait_returns_1_when_the_role_fails(self):
        launch_id = self.start(env={**self.env, "FAKE_EXIT": "4"})
        result = self.wait(launch_id)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("FAILED", result.stdout)
        self.assertEqual(self.status_file(launch_id)["exit_code"], 4)

    def test_the_gates_run_on_a_dirty_worktree_and_a_failure_fails_the_launch(self):
        self.config(stop_gate=True, lint_command="true", test_command="echo gate-broke; exit 3")
        launch_id = self.start(env={**self.env, "FAKE_DIRTY": "1"})
        result = self.wait(launch_id)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        gate = self.status_file(launch_id)["gate"]
        self.assertEqual(gate["code"], 2)
        self.assertIn("test_command", gate["message"])
        self.assertIn("gate-broke", gate["message"])

    def test_passing_gates_on_a_dirty_worktree_are_recorded_as_passed(self):
        marker = Path(self.temp.name) / "gate-ran"
        self.config(stop_gate=True, lint_command=f"touch {marker}", test_command="true")
        launch_id = self.start(env={**self.env, "FAKE_DIRTY": "1"})
        self.assertEqual(self.wait(launch_id).returncode, 0)
        self.assertTrue(marker.exists())
        self.assertEqual(self.status_file(launch_id)["gate"]["code"], 0)

    def test_the_gates_do_not_run_on_a_clean_worktree(self):
        marker = Path(self.temp.name) / "gate-ran"
        self.config(stop_gate=True, lint_command=f"touch {marker}", test_command="true")
        launch_id = self.start()
        self.assertEqual(self.wait(launch_id).returncode, 0)
        self.assertFalse(marker.exists())

    def test_the_process_guard_records_a_lingering_process_and_stop_ends_it(self):
        launch_id = self.start(env={**self.env, "FAKE_LINGER": "1"})
        result = self.wait(launch_id)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("process guard", result.stdout.lower())
        guard = self.status_file(launch_id)["guard"]
        self.assertEqual(len(guard), 1)
        pid = guard[0]["pid"]
        self.assertTrue(alive(pid))
        stopped = self.launch("stop", launch_id)
        self.assertEqual(stopped.returncode, 0, stopped.stdout + stopped.stderr)
        deadline = time.monotonic() + 10
        while alive(pid) and time.monotonic() < deadline:
            time.sleep(0.1)
        self.assertFalse(alive(pid))

    def test_wait_returns_2_at_its_timeout_and_stop_ends_the_role(self):
        launch_id = self.start(env={**self.env, "FAKE_SLEEP": "60"})
        began = time.monotonic()
        result = self.wait(launch_id, timeout="1")
        self.assertLess(time.monotonic() - began, 10)
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertTrue(result.stdout.startswith("TIMEOUT:"))
        status = self.status_file(launch_id)
        self.assertEqual(status["state"], "running")
        role, launcher = status["role_pid"], status["launcher_pid"]
        self.assertTrue(alive(role))
        stopped = self.launch("stop", launch_id)
        self.assertEqual(stopped.returncode, 0, stopped.stdout + stopped.stderr)
        # The launch's own worktree is named in the stop message: this ties the claim the
        # forged-worktree test rules out to the text the launcher prints today.
        own = Path(os.path.realpath(self.main)) / ".agents" / "worktrees" / launch_id
        self.assertIn(f"{STOP_REMOVAL_CLAIM} {own}{STOP_REMOVAL_SANDBOX}", stopped.stdout)
        self.assertFalse(alive(role))
        self.assertFalse(alive(launcher))
        final = self.status_file(launch_id)
        self.assertEqual(final["state"], "failed")
        self.assertTrue(final["stopped"])
        self.assertEqual(self.wait(launch_id).returncode, 1)

    def test_stop_ends_only_recorded_processes(self):
        # A process that is not the launch's, even one with the same command line in the
        # worktree's parent, is left alone.
        bystander = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"],
                                     cwd=self.main)
        self.addCleanup(bystander.wait)
        self.addCleanup(bystander.terminate)
        launch_id = self.start(env={**self.env, "FAKE_SLEEP": "60"})
        self.assertEqual(self.launch("stop", launch_id).returncode, 0)
        self.assertIsNone(bystander.poll())

    def bystander(self, cwd=None):
        """A process this test starts, in a session and group of its own, cleaned up after."""
        process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"],
                                   cwd=cwd or self.main, start_new_session=True)
        self.addCleanup(process.wait)
        self.addCleanup(process.terminate)
        stat = (session_guard.PROC / str(process.pid) / "stat").read_text()
        return process, stat[stat.rfind(")") + 2:].split()[19]

    def forged_status(self, pid, start):
        """A status.json that names `pid` as the supervisor, the role, and a guard entry."""
        return {"state": "running", "launcher_pid": pid, "launcher_start": start,
                "role_pid": pid, "role_start": start, "stopped": False,
                "guard": [{"pid": pid, "start": start, "group": pid, "role_group": True,
                           "command": "sleep"}]}

    def test_stop_ignores_a_status_file_that_names_a_bystander(self):
        # A status.json rewritten to name another process, its start time read from /proc, does
        # not aim `stop` at it: the supervisor comes from the launch record and must still be
        # this script supervising this launch, and a guard entry must still run in the worktree.
        bystander, start = self.bystander()
        launch_id = self.start()
        self.assertEqual(self.wait(launch_id).returncode, 0)
        path = self.common / "agents" / "launches" / launch_id / "status.json"
        path.write_text(json.dumps({**self.status_file(launch_id),
                                    **self.forged_status(bystander.pid, start)}))
        self.launch("stop", launch_id)
        time.sleep(0.5)
        self.assertIsNone(bystander.poll())

    def test_stop_ignores_a_forged_launch_record_that_names_a_bystander(self):
        # A record line appended by hand, with a matching status.json, names a launch the
        # launcher never started: its pid is no supervisor of it, and its worktree is not the
        # launch's own, so `stop` signals nothing.
        bystander, start = self.bystander(cwd=self.main)
        launch_id = "0123456789abcdef"
        self.common.joinpath("agents").mkdir(exist_ok=True)
        with open(self.common / "agents" / "launches.jsonl", "a") as handle:
            handle.write(json.dumps({"id": launch_id, "role": "reviewer", "pr": 7,
                                     "base": "feat/sprint-1-x", "head_at_start": HEAD,
                                     "worktree": str(self.main), "launcher_pid": bystander.pid,
                                     "time": "2026-01-01T00:00:00Z"}) + "\n")
        state = self.common / "agents" / "launches" / launch_id
        state.mkdir(parents=True)
        (state / "status.json").write_text(json.dumps(self.forged_status(bystander.pid, start)))
        self.launch("stop", launch_id)
        time.sleep(0.5)
        self.assertIsNone(bystander.poll())

    def forge_launch(self, launch_id, worktree, pid, start):
        """A record line and a status.json written by hand for a launch never started."""
        self.common.joinpath("agents").mkdir(exist_ok=True)
        with open(self.common / "agents" / "launches.jsonl", "a") as handle:
            handle.write(json.dumps({"id": launch_id, "role": "reviewer", "pr": 7,
                                     "base": "feat/sprint-1-x", "head_at_start": HEAD,
                                     "worktree": str(worktree), "launcher_pid": pid,
                                     "time": "2026-01-01T00:00:00Z"}) + "\n")
        state = self.common / "agents" / "launches" / launch_id
        state.mkdir(parents=True)
        (state / "status.json").write_text(json.dumps(self.forged_status(pid, start)))

    def test_stop_ignores_a_worktree_path_that_is_a_symlink_to_a_bystander(self):
        # `.agents/worktrees/<id>`, or a directory above it, made a symlink to a directory where
        # a bystander runs, with a forged record naming that path literally, does not let `stop`
        # signal the bystander: the worktree must be the real, registered directory itself.
        elsewhere = Path(self.temp.name) / "elsewhere"
        elsewhere.mkdir()
        worktrees = self.main / ".agents" / "worktrees"
        cases = {"0123456789abcdef": "the id is a symlink",
                 "0123456789abcde0": "worktrees is a symlink",
                 "0123456789abcde1": "a plain directory, not a registered worktree"}
        for launch_id, case in cases.items():
            with self.subTest(case=case):
                if case == "the id is a symlink":
                    worktrees.mkdir(parents=True)
                    (worktrees / launch_id).symlink_to(elsewhere, target_is_directory=True)
                    cwd = elsewhere
                elif case == "worktrees is a symlink":
                    real = Path(self.temp.name) / "real-worktrees"
                    (real / launch_id).mkdir(parents=True)
                    worktrees.rename(Path(self.temp.name) / "saved-worktrees")
                    worktrees.symlink_to(real, target_is_directory=True)
                    cwd = real / launch_id
                else:
                    worktrees.unlink()
                    (worktrees / launch_id).mkdir(parents=True)
                    cwd = worktrees / launch_id
                bystander, start = self.bystander(cwd=cwd)
                self.forge_launch(launch_id, worktrees / launch_id, bystander.pid, start)
                result = self.launch("stop", launch_id)
                time.sleep(0.5)
                self.assertIsNone(bystander.poll(), result.stdout + result.stderr)
                self.assertIn(f"not its own worktree {worktrees / launch_id}", result.stdout)
                self.assertIn(f"STOPPED: no process of launch {launch_id}", result.stdout)
                self.assertNotIn(STOP_REMOVAL_CLAIM, result.stdout)

    def test_a_stop_before_the_role_starts_prevents_the_start(self):
        # A SIGTERM that arrives after the record is appended and before the role starts ends
        # the launch at once: the role never starts. The signal goes to this test's own process,
        # which runs `supervise` in process with its handlers restored after.
        launcher = load_launcher()
        launch_id = self.supervise_state()
        appended = launcher.append_record

        def append_then_stop(common, record):
            appended(common, record)
            os.kill(os.getpid(), launcher.signal.SIGTERM)

        saved = {signum: launcher.signal.getsignal(signum)
                 for signum in (launcher.signal.SIGTERM, launcher.signal.SIGINT)}
        started = []
        try:
            # Caught here too, should the signal arrive before `supervise` installs its handler.
            launcher.signal.signal(launcher.signal.SIGTERM, lambda signum, frame: None)
            launcher.append_record = append_then_stop
            popen = launcher.subprocess.Popen

            def record_the_role(command, *args, **kwargs):
                # git still runs (the worktree check lists worktrees); the role never would.
                if command[0] != launcher.RUNTIME_COMMAND[0]:
                    return popen(command, *args, **kwargs)
                started.append(command)
                return None

            # `supervise` judges its checkout from its working directory, as `start` runs it.
            here = os.getcwd()
            os.chdir(self.main)
            self.addCleanup(os.chdir, here)
            with mock.patch.object(launcher.subprocess, "Popen", record_the_role):
                code = launcher.main(["supervise", launch_id, "--common", str(self.common)],
                                     env=self.env)
        finally:
            for signum, handler in saved.items():
                launcher.signal.signal(signum, handler)
        self.assertEqual(started, [])
        self.assertEqual(code, 1)
        status = self.status_file(launch_id)
        self.assertEqual(status["state"], "failed")
        self.assertTrue(status["stopped"])
        self.assertIsNone(status["role_pid"])


def ps_runs(pid):
    """Whether `pid` runs and is no zombie, read from the system ps (no /proc needed)."""
    result = subprocess.run([PS, "-o", "stat=", "-p", str(pid)], capture_output=True, text=True,
                            timeout=30)
    state = result.stdout.strip()
    return result.returncode == 0 and bool(state) and not state.startswith("Z")


def ps_group(pgid):
    """The pids of the running processes in the process group `pgid`, from the system ps."""
    result = subprocess.run([PS, "-A", "-o", "pid=", "-o", "pgid=", "-o", "stat="],
                            capture_output=True, text=True, timeout=30, check=True)
    rows = [line.split() for line in result.stdout.splitlines()]
    return {int(row[0]) for row in rows
            if len(row) >= 3 and row[1] == str(pgid) and not row[2].startswith("Z")}


def wait_for(predicate, seconds=10):
    deadline = time.monotonic() + seconds
    while not predicate() and time.monotonic() < deadline:
        time.sleep(0.05)
    return predicate()


@unittest.skipUnless(PS, NO_PS)
class NoProcIdentityTest(unittest.TestCase):
    """Process identity without /proc (macOS): the start identity, liveness, the process group,
    and the supervisor check come from the system ps (#1123). session_guard.PROC points at a
    missing directory, so this runs the macOS path on Linux too."""

    def setUp(self):
        self.launcher = load_launcher()
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        # Resolved, as `start` names the script it runs: on macOS the temporary directory is
        # under /var, a symlink to /private/var, and ps prints the path as it was run (#1349).
        self.temp = Path(os.path.realpath(temp.name))
        patcher = mock.patch.object(session_guard, "PROC", self.temp / "no-proc")
        patcher.start()
        self.addCleanup(patcher.stop)

    def sleeper(self, *argv, seconds=60):
        """A process that sleeps, reaped after the test; `argv` are its extra arguments."""
        process = subprocess.Popen([sys.executable, "-c", f"import time; time.sleep({seconds})",
                                    *argv], start_new_session=True)
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)
        return process

    def test_a_running_process_has_a_start_identity_and_is_alive(self):
        process = self.sleeper()
        start = self.launcher.process_start(process.pid)
        self.assertIsInstance(start, str)
        self.assertTrue(start)
        self.assertEqual(self.launcher.process_start(process.pid), start)
        self.assertTrue(self.launcher.alive(process.pid, start))

    def test_a_process_that_exited_is_not_alive_reaped_or_zombie(self):
        process = self.sleeper(seconds=60)
        start = self.launcher.process_start(process.pid)
        self.assertTrue(self.launcher.alive(process.pid, start))
        process.kill()
        # Not reaped yet: the zombie is no live process.
        self.assertTrue(wait_for(lambda: not ps_runs(process.pid)))
        self.assertFalse(self.launcher.alive(process.pid, start))
        process.wait()
        self.assertFalse(self.launcher.alive(process.pid, start))
        self.assertIsNone(self.launcher.process_start(process.pid))

    def test_a_reused_pid_is_not_alive(self):
        # A pid that now names another process than the one recorded: the recorded start
        # identity (here that of a process started long before) no longer matches.
        process = self.sleeper()
        own = self.launcher.process_start(process.pid)
        older = self.launcher.process_start(1)
        self.assertIsNotNone(older)
        self.assertNotEqual(own, older)
        self.assertTrue(self.launcher.alive(process.pid, own))
        self.assertFalse(self.launcher.alive(process.pid, older))
        self.assertFalse(self.launcher.alive(process.pid, None))
        self.assertFalse(self.launcher.signal_process(process.pid, older,
                                                      self.launcher.signal.SIGTERM))
        self.assertIsNone(process.poll())

    def test_the_process_group_comes_from_ps(self):
        process = self.sleeper()
        self.assertEqual(self.launcher.process_group(process.pid), os.getpgid(process.pid))
        self.assertIsNone(self.launcher.process_group(None))

    def test_stop_signals_a_live_process_with_its_start_identity(self):
        process = self.sleeper()
        start = self.launcher.process_start(process.pid)
        self.assertTrue(self.launcher.signal_process(process.pid, start,
                                                     self.launcher.signal.SIGTERM))
        self.assertEqual(process.wait(timeout=10), -self.launcher.signal.SIGTERM)

    def test_the_supervisor_check_reads_the_command_line_from_ps(self):
        # is_supervisor compares the arguments after the interpreter with this script running
        # `supervise <id> --common <common>`; the script path is pointed at a stand-in that sleeps.
        script = self.temp / "stand-in.py"
        script.write_text("import time; time.sleep(60)\n")
        self.launcher.__file__ = str(script)
        common = self.temp / "repo" / ".git"
        process = subprocess.Popen([sys.executable, str(script), "supervise", "ab" * 8,
                                    "--common", str(common)], start_new_session=True)
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)
        self.assertTrue(wait_for(lambda: self.launcher.is_supervisor(process.pid, common,
                                                                     "ab" * 8)))
        self.assertFalse(self.launcher.is_supervisor(process.pid, common, "cd" * 8))
        self.assertFalse(self.launcher.is_supervisor(process.pid, self.temp / "other", "ab" * 8))
        bystander = self.sleeper(str(script), "supervise", "ab" * 8, "--common", str(common))
        self.assertFalse(self.launcher.is_supervisor(bystander.pid, common, "ab" * 8))

    @unittest.skipUnless(HAS_PROC, NO_PROC)
    def test_with_proc_the_identity_is_the_stat_start_time_and_ps_never_runs(self):
        # Linux keeps its /proc identity (stat field 22, clock ticks since boot) unchanged.
        with mock.patch.object(session_guard, "PROC", PROC_ROOT):
            self.check_proc_identity()

    def check_proc_identity(self):
        process = self.sleeper()
        stat = (session_guard.PROC / str(process.pid) / "stat").read_text()
        ticks = stat[stat.rfind(")") + 2:].split()[19]
        with mock.patch.object(self.launcher.subprocess, "run",
                               side_effect=AssertionError("ps ran on a host with /proc")):
            self.assertEqual(self.launcher.process_start(process.pid), ticks)
            self.assertTrue(self.launcher.alive(process.pid, ticks))
            self.assertEqual(self.launcher.process_group(process.pid), os.getpgid(process.pid))
            self.assertFalse(self.launcher.is_supervisor(process.pid, self.temp, "ab" * 8))
            process.kill()
            process.wait()
            self.assertFalse(self.launcher.alive(process.pid, ticks))


class UnknownLivenessTest(unittest.TestCase):
    """alive() answers None (unknown) when ps cannot tell, and no caller reads that as ended:
    signal_process signals nothing, wait keeps waiting, and stop reports what it cannot tell
    (#1217, AC4). session_guard.PROC points at a missing directory, so ps answers, as on macOS;
    ps itself is stood in for, so this needs no system ps."""

    LAUNCH_ID = "ab" * 8
    SUPERVISOR = 4242
    ROLE = 4343

    def setUp(self):
        self.launcher = load_launcher()
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.temp = Path(temp.name)
        patcher = mock.patch.object(session_guard, "PROC", self.temp / "no-proc")
        patcher.start()
        self.addCleanup(patcher.stop)
        self.common = self.temp / "repo" / ".git"

    def ps_answers(self, returncode=0, stdout="", stderr="", error=None, program="/bin/ps"):
        """Stand in for the system ps (found at `program`, None for none): it raises `error`, or
        exits `returncode` printing `stdout` and `stderr`."""
        liveness = self.launcher.process_liveness

        def run(command, **_):
            if error is not None:
                raise error
            return subprocess.CompletedProcess(command, returncode, stdout, stderr)
        stack = contextlib.ExitStack()
        stack.enter_context(mock.patch.object(liveness.shutil, "which", return_value=program))
        stack.enter_context(mock.patch.object(liveness.subprocess, "run", side_effect=run))
        return stack

    def no_signal(self):
        return mock.patch.object(self.launcher.os, "kill",
                                 side_effect=AssertionError("signalled on a guess"))

    def test_a_ps_that_cannot_tell_answers_unknown(self):
        cases = {"not found": {"program": None},
                 "timed out": {"error": subprocess.TimeoutExpired("ps", 10)},
                 "unable to start": {"error": PermissionError("ps")},
                 "an error exit": {"returncode": 2, "stderr": "ps: bad option\n"},
                 "exit 1 with a message": {"returncode": 1, "stderr": "ps: no access\n"},
                 "killed": {"returncode": -9}}
        for name, answer in cases.items():
            with self.subTest(name), self.ps_answers(**answer):
                self.assertIsNone(self.launcher.alive(os.getpid(), "Mon Jan 1 00:00:00 2026"))

    def test_another_start_or_an_unlisted_pid_still_answers_not_alive(self):
        line = "S 7 Mon Jan  1 00:00:00 2026\n"
        with self.ps_answers(stdout=line):
            self.assertIs(self.launcher.alive(os.getpid(), "Mon Jan 1 00:00:00 2026"), True)
            self.assertIs(self.launcher.alive(os.getpid(), "Tue Jan 2 00:00:00 2026"), False)
            self.assertIs(self.launcher.alive(os.getpid(), None), False)
        with self.ps_answers(returncode=1), \
                mock.patch.object(self.launcher.process_liveness.os, "kill",
                                  side_effect=ProcessLookupError):
            self.assertIs(self.launcher.alive(os.getpid(), "Mon Jan 1 00:00:00 2026"), False)
        self.assertIs(self.launcher.alive(None, "Mon Jan 1 00:00:00 2026"), False)

    def test_signal_process_signals_nothing_when_it_cannot_tell(self):
        with mock.patch.object(self.launcher, "alive", return_value=None), self.no_signal():
            self.assertIsNone(self.launcher.signal_process(
                self.ROLE, "start", self.launcher.signal.SIGTERM))
        with mock.patch.object(self.launcher, "alive", return_value=False), self.no_signal():
            self.assertIs(self.launcher.signal_process(
                self.ROLE, "start", self.launcher.signal.SIGTERM), False)

    def write_status(self, **status):
        state = self.launcher.state_dir(self.common, self.LAUNCH_ID)
        state.mkdir(parents=True)
        (state / "status.json").write_text(json.dumps(status))

    def test_wait_keeps_waiting_when_it_cannot_tell_whether_the_supervisor_runs(self):
        self.write_status(state="running", launcher_pid=self.SUPERVISOR, launcher_start="s")
        with mock.patch.object(self.launcher, "alive", return_value=None):
            self.assertIsNone(self.launcher.settled(self.common, self.LAUNCH_ID))
        with mock.patch.object(self.launcher, "alive", return_value=False):
            self.assertEqual(self.launcher.settled(self.common, self.LAUNCH_ID)["state"],
                             "failed")

    def stop(self, answer):
        """Run `stop` with every liveness answer `answer`: (exit code, output)."""
        self.write_status(state="running", launcher_pid=self.SUPERVISOR, launcher_start="s",
                          role_pid=self.ROLE, role_start="r")
        record = {"id": self.LAUNCH_ID, "role": "reviewer", "pr": 7,
                  "launcher_pid": self.SUPERVISOR, "worktree": None}
        ticks = iter(range(0, 10_000, 5))
        output = io.StringIO()
        with mock.patch.object(self.launcher, "repository",
                               return_value=(self.common, self.common.parent)), \
                mock.patch.object(self.launcher, "find_record", return_value=record), \
                mock.patch.object(self.launcher, "alive", return_value=answer), \
                mock.patch.object(self.launcher, "is_supervisor", return_value=True), \
                mock.patch.object(self.launcher, "worktree_pids", return_value={self.ROLE}), \
                self.no_signal(), contextlib.redirect_stdout(output):
            code = self.launcher.command_stop(
                self.launcher.argparse.Namespace(id=self.LAUNCH_ID),
                sleep=lambda seconds: None, clock=lambda: next(ticks))
        return code, output.getvalue()

    def test_stop_signals_nothing_and_reports_what_it_cannot_tell(self):
        code, output = self.stop(None)
        self.assertEqual(code, 1)
        self.assertNotIn("STOPPED", output)
        self.assertIn(f"Cannot tell whether {self.SUPERVISOR}, {self.ROLE} of launch "
                      f"{self.LAUNCH_ID} still run", output)

    def test_the_supervisor_check_answers_unknown_when_ps_cannot_tell(self):
        # A failed ps says nothing about which command a pid runs: unknown, never "not the
        # supervisor" (#1349, AC5). A ps that runs and lists no such pid is still no.
        cases = {"not found": {"program": None},
                 "timed out": {"error": subprocess.TimeoutExpired("ps", 10)},
                 "unable to start": {"error": PermissionError("ps")},
                 "an error exit": {"returncode": 2, "stderr": "ps: bad option\n"},
                 "exit 1 with a message": {"returncode": 1, "stderr": "ps: no access\n"},
                 "killed": {"returncode": -9}}
        for name, answer in cases.items():
            with self.subTest(name), self.ps_answers(**answer):
                self.assertIsNone(self.launcher.is_supervisor(
                    self.SUPERVISOR, self.common, self.LAUNCH_ID))
        with self.ps_answers(returncode=1):
            self.assertIs(self.launcher.is_supervisor(
                self.SUPERVISOR, self.common, self.LAUNCH_ID), False)

    def test_stop_cannot_tell_when_the_supervisor_check_cannot(self):
        # The supervisor's pid runs with its recorded start, but ps fails when asked for its
        # command line: stop signals nothing and says it cannot tell, never STOPPED.
        self.write_status(state="running", launcher_pid=self.SUPERVISOR, launcher_start="s",
                          role_pid=self.ROLE, role_start="r")
        record = {"id": self.LAUNCH_ID, "role": "reviewer", "pr": 7,
                  "launcher_pid": self.SUPERVISOR, "worktree": None}
        ticks = iter(range(0, 10_000, 5))
        output = io.StringIO()
        with mock.patch.object(self.launcher, "repository",
                               return_value=(self.common, self.common.parent)), \
                mock.patch.object(self.launcher, "find_record", return_value=record), \
                mock.patch.object(self.launcher, "alive",
                                  side_effect=lambda pid, start: pid == self.SUPERVISOR), \
                mock.patch.object(self.launcher, "worktree_pids", return_value={self.ROLE}), \
                self.ps_answers(error=subprocess.TimeoutExpired("ps", 10)), \
                self.no_signal(), contextlib.redirect_stdout(output):
            code = self.launcher.command_stop(
                self.launcher.argparse.Namespace(id=self.LAUNCH_ID),
                sleep=lambda seconds: None, clock=lambda: next(ticks))
        self.assertEqual(code, 1, output.getvalue())
        self.assertNotIn("STOPPED", output.getvalue())
        self.assertNotIn("Asked the supervisor", output.getvalue())
        self.assertIn(f"Cannot tell whether {self.SUPERVISOR} of launch {self.LAUNCH_ID} still "
                      "run", output.getvalue())

    def test_stop_reports_stopped_when_nothing_runs(self):
        code, output = self.stop(False)
        self.assertEqual(code, 0)
        self.assertIn("STOPPED", output)
        self.assertNotIn("Cannot tell", output)


@slow
@unittest.skipUnless(PS, NO_PS)
class NoProcLauncherProcessTest(LauncherHarness):
    """start, wait, status, and stop as real processes that see no /proc, as on macOS (#1123):
    every Python process the test starts loads a sitecustomize that points session_guard.PROC at
    a missing directory. No macOS host runs this in the template's CI."""

    def setUp(self):
        super().setUp()
        site = Path(self.temp.name) / "no-proc-site"
        site.mkdir()
        (site / "sitecustomize.py").write_text(NO_PROC_SITECUSTOMIZE.format(
            policy=str(POLICY_DIR), missing=str(Path(self.temp.name) / "no-proc")))
        self.env["PYTHONPATH"] = str(site)

    def cleanup(self):
        for launch_id in self.launched:
            self.launch("stop", launch_id)
        for launch_id in self.launched:
            status = self.status_file(launch_id)
            for key in ("launcher_pid", "role_pid"):
                pid = status.get(key)
                if pid:
                    self.assertFalse(ps_runs(pid), f"{key} {pid} still runs")
        self.temp.cleanup()

    def test_the_children_see_no_proc(self):
        seen = subprocess.run([sys.executable, "-c", "import session_guard; "
                               "print(session_guard.PROC.exists())"],
                              env=self.env, capture_output=True, text=True, timeout=30)
        self.assertEqual(seen.stdout.strip(), "False", seen.stderr)

    def test_a_launch_records_a_start_identity_for_the_launcher_and_the_role(self):
        launch_id = self.start(env={**self.env, "FAKE_SLEEP": "60"})
        status = self.status_file(launch_id)
        self.assertEqual(status["state"], "running")
        for pid, start in (("launcher_pid", "launcher_start"), ("role_pid", "role_start")):
            with self.subTest(pid=pid):
                self.assertIsInstance(status[start], str)
                self.assertTrue(status[start])
                self.assertTrue(ps_runs(status[pid]))

    def test_wait_returns_only_once_the_launch_ends(self):
        launch_id = self.start(env={**self.env, "FAKE_SLEEP": "3"})
        result = self.wait(launch_id, timeout="60")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("DONE", result.stdout)
        self.assertNotIn("ended without a result", result.stdout)
        self.assertEqual(self.status_file(launch_id)["state"], "done")
        self.assertIn("Process guard: skipped (no /proc).", result.stdout)

    def test_wait_times_out_while_the_supervisor_runs(self):
        launch_id = self.start(env={**self.env, "FAKE_SLEEP": "60"})
        result = self.wait(launch_id, timeout="2")
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertTrue(result.stdout.startswith("TIMEOUT:"), result.stdout)
        self.assertEqual(self.status_file(launch_id)["state"], "running")

    def test_stop_ends_the_role_and_its_process_group(self):
        launch_id = self.start(env={**self.env, "FAKE_SLEEP": "60", "FAKE_LINGER": "1"})
        status = self.status_file(launch_id)
        role, launcher = status["role_pid"], status["launcher_pid"]
        # The role and the child it started share the role's process group.
        self.assertTrue(wait_for(lambda: len(ps_group(role)) >= 2), ps_group(role))
        stopped = self.launch("stop", launch_id)
        self.assertEqual(stopped.returncode, 0, stopped.stdout + stopped.stderr)
        self.assertIn(f"Asked the supervisor {launcher}", stopped.stdout)
        self.assertTrue(wait_for(lambda: not ps_group(role)), ps_group(role))
        self.assertFalse(ps_runs(launcher))
        final = self.status_file(launch_id)
        self.assertEqual(final["state"], "failed")
        self.assertTrue(final["stopped"])


class AgyRuntime:
    """The agy runtime uses the same launch record contract as grok (#829, #1389), and reads
    the same reviewer definition from the base, `.claude/agents/reviewer.md`."""

    MODELS_KEY = "antigravity"  # the agent records' name for the launcher's `agy`
    MODEL_FLAG = "--model"
    REPORTS_MODEL = False  # agy prints plain text, which is never read for a model (#1173)

    def setUp(self):
        super().setUp()
        write_python_fake(self.bin / "agy", FAKE_AGY)

    def start_args(self):
        return ("start", "--runtime", "agy", "--role", "reviewer", "--pr", "7",
                "--brief-file", str(self.brief))

    def start(self, *extra, env=None, cwd=None):
        result = self.launch(*self.start_args(), *extra, env=env, cwd=cwd)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        launch_id = re.search(r"\b([0-9a-f]{16})\b", result.stdout).group(1)
        self.launched.append(launch_id)
        return launch_id


class AgyLauncherRefusalTest(AgyRuntime, LauncherRefusalTest):
    """The refusals under the agy runtime."""


class SymlinkedRoot:
    """Every path the test names goes through a symlink, as on macOS, where the temporary
    directory is under `/var`, a symlink to `/private/var`: git and the launcher see the main
    checkout at its resolved path, and a launch file names it as the test does (#1349)."""

    SYMLINKED_ROOT = True


class SymlinkedLauncherRefusalTest(SymlinkedRoot, LauncherRefusalTest):
    """The refusals with the main checkout reached through a symlink: each still refuses for
    its own reason, never because the two spellings of one directory differ (#1349)."""


class NoProcChildren:
    """Every Python process the test starts sees no /proc: a sitecustomize on PYTHONPATH points
    session_guard.PROC at a missing directory, as on macOS (#1123)."""

    def setUp(self):
        super().setUp()
        site = Path(self.temp.name) / "no-proc-site"
        site.mkdir()
        (site / "sitecustomize.py").write_text(NO_PROC_SITECUSTOMIZE.format(
            policy=str(POLICY_DIR), missing=str(Path(self.temp.name) / "no-proc")))
        self.env["PYTHONPATH"] = str(site)


class MacOSLauncherRefusalTest(NoProcChildren, SymlinkedRoot, LauncherRefusalTest):
    """The refusals under both conditions of the macOS runner, faked on Linux: the main checkout
    reached through a symlink, and no /proc in the launcher it runs (#1349)."""


@slow
@unittest.skipUnless(HAS_PROC, NO_PROC)
class AgyLauncherProcessTest(AgyRuntime, LauncherProcessTest):
    """The process tests under the agy runtime."""

    def test_a_launch_records_before_the_role_starts_and_binds_its_environment(self):
        self.test_agy_start_records_before_the_role_and_builds_the_right_command()

    def test_agy_start_records_before_the_role_and_builds_the_right_command(self):
        launch_id = self.start("--model", "gpt-test")
        self.assertEqual(self.wait(launch_id).returncode, 0)
        [log] = self.agent_log()
        self.assertEqual(log["argv"][:2], ["--model", "gpt-test"])
        print_index = log["argv"].index("--print") + 1
        self.assertTrue(log["argv"][print_index].startswith("BASE-REVIEWER-BODY"))
        self.assertEqual(log["argv"][-1], "--dangerously-skip-permissions")
        [record] = self.records()
        self.assertEqual(record["id"], launch_id)
        self.assertEqual(self.status_file(launch_id)["result"], "REVIEW DONE")


@slow
@unittest.skipUnless(HAS_PROC, NO_PROC)
class GrokLauncherProcessTest(LauncherHarness):
    """What only the Grok Build runtime does, as real processes (#1389)."""

    def test_the_cursor_name_is_refused_before_anything_is_created(self):
        # #1390 AC2: Sprint 79d removes the name, which ran grok; nothing starts.
        result = self.launch(*self.start_args(), "--runtime", "cursor", "--model", "grok-4.7")
        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
        self.assertIn("invalid choice: 'cursor'", result.stdout + result.stderr)
        self.assertEqual(self.records(), [])

    def test_the_grok_runtime_runs_grok_and_records_grok(self):
        # #1389 AC2: the grok command, and a record that names `grok`.
        result = self.launch(*self.start_args(), "--runtime", "grok", "--model", "grok-4.7")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        launch_id = re.search(r"\b([0-9a-f]{16})\b", result.stdout).group(1)
        self.launched.append(launch_id)
        self.assertEqual(self.wait(launch_id).returncode, 0)
        [log] = self.agent_log()
        session = self.status_file(launch_id)["session_id"]
        state = self.common / "agents" / "launches" / launch_id
        self.assertEqual(log["argv"], [*GROK_FLAGS, "--prompt-file", str(state / "prompt.md"),
                                       "-s", session, "-m", "grok-4.7"])
        [record] = self.records()
        self.assertEqual(record["runtime"], "grok")
        # The record contract is unchanged: the same keys as before #1389.
        self.assertEqual(set(record), {"id", "role", "pr", "base", "head_at_start", "worktree",
                                       "launcher_pid", "time", "model", "runtime"})

    def test_the_effort_and_the_turn_limit_reach_grok_when_the_route_gives_them(self):
        # AC1: `--reasoning-effort` (G/14-headless-mode.md:63) and `--max-turns` (:62).
        launch_id = self.start("--model", "grok-4.7", "--effort", "high", "--max-turns", "40")
        self.assertEqual(self.wait(launch_id).returncode, 0)
        [log] = self.agent_log()
        self.assertEqual(log["argv"][-6:], ["-m", "grok-4.7", "--reasoning-effort", "high",
                                            "--max-turns", "40"])
        Path(self.env["FAKE_LOG"]).unlink()
        launch_id = self.start("--effort", "default")
        self.assertEqual(self.wait(launch_id).returncode, 0)
        [log] = self.agent_log()
        self.assertNotIn("--reasoning-effort", log["argv"])
        self.assertNotIn("--max-turns", log["argv"])

    def test_start_refuses_an_effort_or_turn_limit_it_cannot_send(self):
        for extra in (("--effort", "turbo"), ("--max-turns", "0"), ("--max-turns", "x"),
                      ("--runtime", "agy", "--effort", "high"),
                      ("--runtime", "agy", "--max-turns", "5")):
            with self.subTest(extra=extra):
                result = self.launch(*self.start_args(), *extra)
                self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
                self.assertEqual(self.records(), [])
                self.assertEqual(self.agent_log(), [])

    def test_a_stream_without_a_result_line_is_not_finished_at_any_exit_code(self):
        # AC3: wait and status report the run as not finished, with its exit code, and never
        # as a success, even at exit 0 (G/14-headless-mode.md:529, :771, :978).
        for code in ("0", "1", "130", "143"):
            with self.subTest(code=code):
                launch_id = self.start(env={**self.env, "FAKE_NO_RESULT": "1",
                                            "FAKE_EXIT": code})
                result = self.wait(launch_id)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertNotIn("DONE", result.stdout)
                self.assertIn(f"exit {code}", result.stdout)
                self.assertIn("not finished", result.stdout)
                status = json.loads(self.launch("status", launch_id).stdout)["status"]
                self.assertEqual((status["state"], status["finished"], status["exit_code"]),
                                 ("failed", False, int(code)))
                self.assertIsNone(status["result"])

    def test_a_finished_run_records_that_it_finished(self):
        launch_id = self.start(env={**self.env, "FAKE_MODEL": "grok-4.7"})
        self.assertEqual(self.wait(launch_id).returncode, 0)
        status = self.status_file(launch_id)
        self.assertEqual((status["state"], status["finished"], status["model_reported"]),
                         ("done", True, "grok-4.7"))


class ProtectedPathTest(unittest.TestCase):
    """agent_launch.py is template-owned and protected in new and updated projects."""

    def test_the_template_config_protects_the_launcher(self):
        config = json.loads((REPO_ROOT / ".agents" / "config.json").read_text())
        self.assertIn("scripts/agent_launch.py", config["protected_paths"])

    def test_the_merge_helper_default_protects_the_launcher(self):
        spec = importlib.util.spec_from_file_location("merge_helper",
                                                      REPO_ROOT / "scripts" / "agent_merge.py")
        helper = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(helper)
        self.assertIn("scripts/agent_launch.py", helper.DEFAULT_PROTECTED_PATHS)
        self.assertNotIn("scripts/agent_launch.py", helper.REQUIRED_PROTECTED_PATHS)
        # The previous default stays recognised, so an update adds the entry (template ADR 0028):
        # the installer compares without the required entries, and the 0.26.0 default is the
        # earlier one just before the 0.27.0 default, the first that holds the launcher (0.35.0
        # appended it, #1562), so a project on it, with or without the runtime hook entries #769
        # made required, gains the launcher.
        required = set(helper.REQUIRED_PROTECTED_PATHS)
        earlier = [[entry for entry in each if entry not in required]
                   for each in helper.EARLIER_DEFAULT_PROTECTED_PATHS]
        holding = [index for index, each in enumerate(earlier)
                   if "scripts/agent_launch.py" in each]
        self.assertTrue(holding)
        self.assertEqual(earlier[holding[0] - 1] + ["scripts/agent_launch.py"],
                         earlier[holding[0]])

    @unittest.skipUnless(MIGRATIONS.exists(),
                         "scripts/install_migrations.json is template-only: the installer does "
                         "not ship it into projects")
    def test_the_migrations_table_records_the_release_that_added_it(self):
        table = json.loads(MIGRATIONS.read_text())
        self.assertIn({"version": "0.27.0", "paths": ["scripts/agent_launch.py"]},
                      table["default_protected_paths"])

    def test_the_installer_ships_the_launcher_and_ignores_launched_worktrees(self):
        text = (REPO_ROOT / "scripts" / "install.sh").read_text()
        files = text[text.index("TEMPLATE_FILES=("):]
        self.assertIn("scripts/agent_launch.py", files[:files.index(")")])
        self.assertIn('"${TARGET_DIR}/scripts/agent_launch.py"', text)
        block = text[text.index('start = "# >>> agent-orchestration template >>>"'):]
        self.assertIn('".agents/worktrees/",', block[:block.index("end,")])


@unittest.skipUnless((REPO_ROOT / "GEMINI.md").exists(), "project has no GEMINI.md")
class IdentityDocumentationTest(unittest.TestCase):
    """The identity file and how each runtime's subagents select it are documented (#1088)."""

    SETUP = REPO_ROOT / ".agents" / "skills" / "setup" / "references" / "7-repository-settings.md"

    def test_the_setup_step_names_the_key_each_runtime_and_the_directory_bypass(self):
        text = self.SETUP.read_text()
        for term in ("agent_identity_env", "Launched roles", "Claude Code subagents",
                     "`.claude/worktrees/`", "Antigravity subagents", "`.agents/worktrees/<id>`",
                     "`git -C <path>`", "later `cd`", "gh api user --jq .login",
                     "`GEMINI.md`, Planning and Delegation, Agent identity"):
            with self.subTest(term=term):
                self.assertIn(term, text)

    def test_the_setup_step_covers_grok_build_subagents(self):
        # Every runtime the template adapts has an entry. Each says what is enforced today (the
        # check run by the subagent, nothing else) and none names #1188 as pending work.
        text = self.SETUP.read_text()
        section = text[text.index("**Selecting it per runtime**"):text.index("**Stop instead of falling back**")]
        for runtime in ("**Grok Build subagents**",):
            with self.subTest(runtime=runtime):
                self.assertIn(runtime, section)
                entry = section[section.index(runtime):].split("\n", 1)[0]
                self.assertNotIn("#1188", entry)
                self.assertIn("gh api user --jq .login", entry)
                self.assertIn("nothing else enforces it (`agent-delivery` Section 13", entry)
        launched = section[section.index("**Launched roles**"):].split("\n", 1)[0]
        self.assertIn("sets neither `GH_CONFIG_DIR` nor `GH_TOKEN` to a value", launched)
        # A file with only GITHUB_TOKEN is still read by gh, so the step must not claim that gh
        # would stay on the caller's login for it: that holds for the git author alone.
        self.assertNotIn("(`gh` would stay on the caller's default login)", launched)
        self.assertIn("with the git author alone, `gh` would keep the caller's login", launched)
        self.assertIn("only `GITHUB_TOKEN`", launched)
        grok = section[section.index("**Grok Build subagents**"):].split("\n", 1)[0]
        self.assertIn("`isolation: worktree`", grok)
        self.assertIn("unverified", grok)

    def test_the_antigravity_adapter_says_how_its_subagents_select_the_identity(self):
        text = (REPO_ROOT / "GEMINI.md").read_text()
        section = text[text.index("## 2. Planning and Delegation"):text.index("## 3.")]
        for term in ("**Agent identity**", "`invoke_subagent`", "../<repo>-ticket-<N>.<M>",
                     "`git -C <path>`", "`agent_identity_env`", "`.agents/worktrees/<id>`",
                     "`setup` Section 7, item 4"):
            with self.subTest(term=term):
                self.assertIn(term, section)


@unittest.skipUnless(MIGRATIONS.exists(),
                     "template-only: a project keeps its own adapters, rules and README")
class IdentityCheckEverywhereTest(unittest.TestCase):
    """Every runtime's subagents select the agent identity or stop before their first write
    (#1188): the brief and the write roles carry the check, each adapter says how its subagents
    select the identity, and the rules table names what enforces it. The rule's home stays
    `setup` Section 7, item 4; these files point to it."""

    DELIVERY = REPO_ROOT / ".agents" / "skills" / "agent-delivery" / "references"
    HOME = "`setup` Section 7, item 4"
    COMMANDS = ("`gh api user --jq .login`", "`git var GIT_AUTHOR_IDENT`")

    def line(self, path, start):
        """The one line of `path` that starts with `start`."""
        [found] = [line for line in path.read_text(encoding="utf-8").splitlines()
                   if line.startswith(start)]
        return found

    def test_the_handoff_brief_carries_the_identity_check(self):
        brief = self.line(self.DELIVERY / "8-sessions-per-unit-of-work.md",
                          "- **The handoff brief**")
        for term in (*self.COMMANDS, self.HOME, "identity check", "agent login",
                     "maintainer's account", "stops"):
            with self.subTest(term=term):
                self.assertIn(term, brief)

    def test_the_write_roles_run_the_identity_check_before_their_first_write(self):
        for role in ("implementer", "integrator", "reviewer"):
            text = (REPO_ROOT / ".claude" / "agents" / f"{role}.md").read_text(encoding="utf-8")
            [check] = [line for line in text.splitlines() if self.COMMANDS[0] in line]
            for term in (*self.COMMANDS, self.HOME, "Before your first write",
                         "maintainer's account", "stop and report"):
                with self.subTest(role=role, term=term):
                    self.assertIn(term, check)

    def test_each_adapter_says_how_its_subagents_select_the_identity_or_stop(self):
        adapters = {"CLAUDE.md": "- **Agent identity**",
                    ".grok/rules/grok-adapter.md": "- **Agent identity**",
                    "GEMINI.md": "- **Agent identity**"}
        for name, start in adapters.items():
            entry = self.line(REPO_ROOT / name, start)
            for term in (self.HOME, "maintainer's account", "environment", "stops"):
                with self.subTest(adapter=name, term=term):
                    self.assertIn(term, entry)

    def test_the_rules_table_names_the_enforcer_of_the_agent_identity(self):
        row = self.line(self.DELIVERY / "13-session-rules-and-their-enforcers.md",
                        "| Agent writes use the agent identity")
        cells = [cell.strip() for cell in row.strip("|").split(" | ")]
        self.assertEqual(len(cells), 3, row)
        self.assertIn(self.HOME, cells[1])
        for term in ("`scripts/agent_launch.py`", "`agent_identity_env`", "`GH_CONFIG_DIR`",
                     "`GH_TOKEN`", "nothing enforces"):
            with self.subTest(term=term):
                self.assertIn(term, cells[2])

    def test_the_readme_and_the_setup_questions_name_the_identity_key(self):
        setup = REPO_ROOT / ".agents" / "skills" / "setup" / "references"
        for path in (REPO_ROOT / "README.md", setup / "1-gather-project-configuration.md"):
            with self.subTest(path=path.name):
                self.assertIn("`agent_identity_env`", path.read_text(encoding="utf-8"))


# It loads and runs a copy of this module: the slow tier (#1617).
@slow
class PortabilityTest(unittest.TestCase):
    """The shipped suite skips, never fails, where a precondition is missing: a project has no
    template-only files (#886), and macOS has no /proc (#889)."""

    def load_copy(self, proc):
        """This module loaded from a scratch checkout without the template-only files, with
        session_guard.PROC at `proc`."""
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        copy = Path(temp.name) / ".agents" / "policy" / "tests" / Path(__file__).name
        copy.parent.mkdir(parents=True)
        copy.write_text(Path(__file__).read_text())
        spec = importlib.util.spec_from_file_location("agent_launch_tests_copy", copy)
        module = importlib.util.module_from_spec(spec)
        self.addCleanup(sys.path.__setitem__, slice(None), list(sys.path))
        with mock.patch.object(session_guard, "PROC", Path(temp.name) / proc):
            spec.loader.exec_module(module)
        return module

    def test_without_proc_every_process_test_skips_with_a_reason(self):
        module = self.load_copy("no-proc")
        for case in (module.LauncherProcessTest, module.AgyLauncherProcessTest):
            with self.subTest(case=case.__name__):
                self.assertTrue(getattr(case, "__unittest_skip__", False))
                self.assertIn("/proc", case.__unittest_skip_why__)
        self.assertFalse(getattr(module.LauncherUnitTest, "__unittest_skip__", False))

    def test_without_proc_the_refusals_run_and_pass_and_only_proc_tests_skip(self):
        # A refusal starts no supervisor, so it needs no /proc and runs on macOS too, for both
        # runtimes (#906), with the main checkout reached through a symlink, and with both that
        # and no /proc in the launcher, as on the macOS runner (#1349); every launcher test that
        # does skip names /proc.
        module = self.load_copy("no-proc")
        loaded = unittest.TestLoader().loadTestsFromModule(module)
        tests = [test for test in flatten(loaded) if "Launcher" in type(test).__name__]
        refusals = [test for test in tests if test._testMethodName in REFUSALS]
        self.assertEqual(len(refusals), 4 * len(REFUSALS))
        for test in refusals:
            with self.subTest(test=test.id()):
                self.assertIsNone(skip_reason(test))
        skipped = [skip_reason(test) for test in tests if skip_reason(test)]
        self.assertTrue(skipped)
        for reason in skipped:
            self.assertIn("/proc", reason)
        # The copy has no scripts/ beside it, so the same tests of this module run, with no /proc
        # in this process.
        result = unittest.TestResult()
        here = unittest.TestSuite(globals()[type(test).__name__](test._testMethodName)
                                  for test in refusals)
        with tempfile.TemporaryDirectory() as temp, \
                mock.patch.object(session_guard, "PROC", Path(temp) / "no-proc"):
            here.run(result)
        self.assertEqual((result.testsRun, result.skipped, result.failures, result.errors),
                         (len(refusals), [], [], []))

    def test_without_proc_the_janitor_tests_that_need_it_skip_naming_it(self):
        # The seven janitor tests the macOS runner failed, and the six that skipped there
        # already: each needs the /proc idle judgement of the process guard (#1349).
        # test_agents_clean.MacOSRunnerTest runs the others without /proc.
        path = Path(__file__).with_name("test_agents_clean.py")
        spec = importlib.util.spec_from_file_location("agents_clean_tests_copy", path)
        module = importlib.util.module_from_spec(spec)
        with tempfile.TemporaryDirectory() as temp, \
                mock.patch.object(session_guard, "PROC", Path(temp) / "no-proc"):
            spec.loader.exec_module(module)
        tests = [test for name in ("AgentsCleanTest", "LauncherWorktreeTest")
                 for test in flatten(unittest.TestLoader().loadTestsFromTestCase(
                     getattr(module, name)))]
        reasons = [skip_reason(test) for test in tests]
        proc = [reason for reason in reasons if reason and "/proc" in reason]
        self.assertEqual(len(proc), 13, [reason for reason in reasons if reason])
        for reason in proc:
            self.assertIn("process guard", reason)

    def test_a_project_skips_the_migrations_table_test_naming_the_file(self):
        module = self.load_copy(session_guard.PROC)
        test = module.ProtectedPathTest.test_the_migrations_table_records_the_release_that_added_it
        self.assertTrue(getattr(test, "__unittest_skip__", False))
        self.assertIn("scripts/install_migrations.json", test.__unittest_skip_why__)

    def test_where_the_preconditions_hold_the_same_tests_run(self):
        # Linux CI in the template repository runs every one of them, as before the skips.
        self.assertEqual(getattr(LauncherProcessTest, "__unittest_skip__", False), not HAS_PROC)
        test = ProtectedPathTest.test_the_migrations_table_records_the_release_that_added_it
        self.assertEqual(getattr(test, "__unittest_skip__", False), not MIGRATIONS.exists())


if __name__ == "__main__":
    unittest.main()
