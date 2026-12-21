"""The main session's stop names a main checkout that left its sprint branch (#1136, #1125).

The Lead stays in the main checkout, on the sprint branch (`agent-delivery` Section 7, step 1).
When that checkout (its `.git` is a directory) is on a detached HEAD or on a sprint ticket
branch while a local `feat/sprint-*` branch exists, the main session's Stop is blocked once with
the drift and the command that switches back; under `stop_hook_active` it is not blocked again.
A linked worktree, a subagent's stop, and a checkout without a local sprint branch keep their
answer.

The report applies only where a Lead delegates tickets (#1269): `delivery_mode` `delegated` or
`prototype` in `.agents/config.json`. In `supervised` mode, the default, the maintainer works on
ticket branches in the main checkout, so a config without the key, with another value, or
missing blocks no stop. A config that cannot be parsed keeps the hook's own answer for it: the
gate is not enforced (exit 1), so nothing blocks.

Run: python3 -m unittest discover -s .agents/policy/tests -p 'test_gate_on_stop_branch_drift.py'
"""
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
sys.path.insert(0, str(Path(__file__).resolve().parent))

import gate_on_stop  # noqa: E402
from script_harness import run_script  # noqa: E402

SPRINT = "feat/sprint-3-demo"
GIT_ENV = {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
           "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com"}


class MainCheckoutBranchDriftTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(os.path.realpath(self._tmp.name)) / "repo"
        self.root.mkdir()
        self.git("init", "-q", "-b", "main")
        (self.root / "README.md").write_text("readme\n")
        self.git("add", "README.md")
        self.git("commit", "-q", "-m", "init")
        self.git("branch", "dev")
        self.git("switch", "-q", "-c", SPRINT)

    def git(self, *args, cwd=None):
        return subprocess.run(["git", "-c", "maintenance.auto=false", *args],
                              cwd=cwd or self.root, env={**os.environ, **GIT_ENV},
                              capture_output=True, text=True, check=True).stdout.strip()

    def stop(self, mode="delegated", **extra):
        """The main session's stop under `delivery_mode` `mode`; None is a config without it."""
        payload = {"hook_event_name": "Stop", **extra}
        return gate_on_stop.run_gate(payload, self.root, self.config(mode))

    @staticmethod
    def config(mode):
        return {} if mode is None else {"delivery_mode": mode}

    def write_config(self, text):
        (self.root / ".agents").mkdir(exist_ok=True)
        (self.root / ".agents" / "config.json").write_text(text)

    def hook(self):
        """The hook's entry point on the main session's stop in the checkout."""
        env = {k: v for k, v in os.environ.items() if k != "CLAUDE_PROJECT_DIR"}
        return run_script(POLICY_DIR / "gate_on_stop.py",
                          input=json.dumps({"hook_event_name": "Stop", "cwd": str(self.root)}),
                          cwd=self.root, env=env)

    def message(self, state):
        """The drift message of the sprint base (#1136), byte for byte."""
        return (f"Branch drift: the main checkout {self.root} is {state}, not on the sprint "
                f"branch {SPRINT}, which the next dispatch starts from. Switch it back with "
                f"`git -C {self.root} switch {SPRINT}`, then sync it with `python3 "
                f"scripts/sprint_sync.py --issue <sprint issue>` (agent-delivery Section 7, "
                f"#1136).")

    def assert_drift(self, state):
        code, message = self.stop()
        self.assertEqual(code, 2, message)
        self.assertIn("Branch drift", message)
        self.assertIn(state, message)
        self.assertIn(f"git -C {self.root} switch {SPRINT}", message)

    def test_a_detached_main_checkout_blocks_the_stop_once(self):
        self.git("switch", "-q", "--detach", SPRINT)
        self.assert_drift("detached")
        self.assertEqual(self.stop(stop_hook_active=True), (0, ""))

    def test_a_ticket_branch_in_the_main_checkout_blocks_the_stop_once(self):
        self.git("switch", "-q", "-c", "fix/ticket-3.2-drift")
        self.assert_drift("fix/ticket-3.2-drift")
        self.assertEqual(self.stop(stop_hook_active=True), (0, ""))

    def test_the_sprint_branch_and_dev_are_no_drift(self):
        self.assertEqual(self.stop(), (0, ""))
        self.git("switch", "-q", "dev")
        self.assertEqual(self.stop(), (0, ""))

    def test_without_a_local_sprint_branch_a_detached_head_is_no_drift(self):
        self.git("switch", "-q", "--detach", SPRINT)
        self.git("branch", "-q", "-D", SPRINT)
        self.assertEqual(self.stop(), (0, ""))

    def test_a_linked_worktree_and_a_subagent_stop_keep_their_answer(self):
        worktree = self.root.parent / "agent-x"
        self.git("worktree", "add", "-q", "--detach", str(worktree), SPRINT)
        config = self.config("delegated")
        code, message = gate_on_stop.run_gate({"hook_event_name": "Stop"}, worktree, config)
        self.assertEqual((code, message), (0, ""))
        self.git("switch", "-q", "--detach", SPRINT)
        code, message = gate_on_stop.run_gate({"hook_event_name": "SubagentStop"}, self.root,
                                              config)
        self.assertNotIn("Branch drift", message)

    def test_the_hook_entry_point_reports_the_drift(self):
        self.git("switch", "-q", "--detach", SPRINT)
        self.write_config(json.dumps({"delivery_mode": "delegated"}))
        result = self.hook()
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn(f"git -C {self.root} switch {SPRINT}", result.stderr)

    # --- the report applies only where a Lead delegates tickets (#1269) -------------------

    def test_supervised_mode_does_not_block_a_ticket_branch_or_a_detached_head(self):
        # AC1: the maintainer's own ticket-branch work in the main checkout is not interrupted.
        self.git("switch", "-q", "-c", "fix/ticket-3.2-drift")
        self.assertEqual(self.stop(mode="supervised"), (0, ""))
        self.git("switch", "-q", "--detach", SPRINT)
        self.assertEqual(self.stop(mode="supervised"), (0, ""))

    def test_a_config_without_a_delegating_mode_does_not_block(self):
        # The template's default is `supervised`: no key, or a value that names no delegating
        # mode, is no report.
        self.git("switch", "-q", "-c", "fix/ticket-3.2-drift")
        for mode in (None, "", "solo", "Delegated", True, ["delegated"]):
            with self.subTest(mode=mode):
                self.assertEqual(self.stop(mode=mode), (0, ""))

    def test_delegated_and_prototype_modes_block_with_the_base_message(self):
        # AC2: the block and its message are those of the sprint base, byte for byte.
        self.git("switch", "-q", "-c", "fix/ticket-3.2-drift")
        on_ticket = self.message("on the ticket branch fix/ticket-3.2-drift")
        for mode in ("delegated", "prototype"):
            with self.subTest(mode=mode, state="ticket branch"):
                self.assertEqual(self.stop(mode=mode), (2, on_ticket))
                self.assertEqual(self.stop(mode=mode, stop_hook_active=True), (0, ""))
        self.git("switch", "-q", "--detach", SPRINT)
        detached = self.message(f"detached at {self.git('rev-parse', '--short=12', 'HEAD')}")
        for mode in ("delegated", "prototype"):
            with self.subTest(mode=mode, state="detached"):
                self.assertEqual(self.stop(mode=mode), (2, detached))
                self.assertEqual(self.stop(mode=mode, stop_hook_active=True), (0, ""))

    def test_branch_drift_takes_the_mode_from_the_config_it_is_given(self):
        # AC1 and AC2 at the function the hook calls: the config decides, nothing else is read.
        self.git("switch", "-q", "-c", "fix/ticket-3.2-drift")
        payload = {"hook_event_name": "Stop"}
        on_ticket = self.message("on the ticket branch fix/ticket-3.2-drift")
        for mode, expected in (("delegated", on_ticket), ("prototype", on_ticket),
                               ("supervised", ""), (None, "")):
            with self.subTest(mode=mode):
                self.assertEqual(
                    gate_on_stop.branch_drift(payload, self.root, self.config(mode)), expected)

    def test_the_modes_are_the_delivery_preflights_and_without_them_nothing_blocks(self):
        # One list of delegating modes in the policy (preflight.DELIVERY_MODES); a hook that
        # cannot import it reports no drift rather than blocking a supervised maintainer.
        import preflight
        self.assertIs(gate_on_stop.preflight, preflight)
        self.git("switch", "-q", "-c", "fix/ticket-3.2-drift")
        with mock.patch.object(gate_on_stop, "preflight", None):
            self.assertEqual(self.stop(mode="delegated"), (0, ""))
        with mock.patch.object(preflight, "DELIVERY_MODES", ("prototype",)):
            self.assertEqual(self.stop(mode="delegated"), (0, ""))
            self.assertEqual(self.stop(mode="prototype")[0], 2)

    def test_the_hook_entry_point_follows_the_config_file(self):
        self.git("switch", "-q", "--detach", SPRINT)
        with self.subTest(config="missing"):
            result = self.hook()
            self.assertEqual((result.returncode, result.stderr), (0, ""))
        self.write_config(json.dumps({"delivery_mode": "supervised"}))
        with self.subTest(config="supervised"):
            result = self.hook()
            self.assertEqual((result.returncode, result.stderr), (0, ""))
        self.write_config(json.dumps({"delivery_mode": "prototype"}))
        with self.subTest(config="prototype"):
            result = self.hook()
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertIn("Branch drift", result.stderr)

    def test_a_config_that_cannot_be_parsed_does_not_block_the_stop(self):
        # The hook's own answer for a broken config holds: the gate is not enforced (exit 1),
        # which blocks nothing, and no drift is reported.
        self.git("switch", "-q", "--detach", SPRINT)
        self.write_config('{"delivery_mode": "delegated"')
        result = self.hook()
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("Stop gate error (not enforced)", result.stderr)
        self.assertNotIn("Branch drift", result.stderr)


class BranchPatternCopiesTest(unittest.TestCase):
    """The hook and the policy carry copies of the sprint and ticket branch patterns of
    scripts/lib/branches.py, which they cannot import: a copy that drifts judges a branch
    otherwise than the scripts do."""

    def test_the_copies_match_scripts_lib_branches(self):
        import policy
        sys.path.insert(0, str(POLICY_DIR.parents[1] / "scripts"))
        from lib import branches
        for name, sprint, ticket in (
                ("gate_on_stop", gate_on_stop.SPRINT_BRANCH, gate_on_stop.TICKET_BRANCH),
                ("policy", policy._SPRINT_BRANCH, policy._SPRINT_TICKET_BRANCH)):
            with self.subTest(module=name):
                self.assertEqual(sprint.pattern, branches.SPRINT_BRANCH.pattern)
                self.assertEqual(ticket.pattern, branches.TICKET_BRANCH.pattern)


if __name__ == "__main__":
    unittest.main()
