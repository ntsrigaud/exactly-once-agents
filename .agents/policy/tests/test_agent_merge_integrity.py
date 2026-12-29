"""Tests for gate `integrity` of scripts/agent_merge.py (template ADR 0070, decision 3; #1720).

Before every agent merge the helper runs checks (a) to (d) of the integrity core
(`.agents/policy/integrity.py`) on the main checkout it runs from, which must be the one that
holds the helper, against E, the commit origin names for the branch the Lead's code comes from,
and refuses on any finding or when `git ls-remote` fails. Each test runs the helper copy of a
clean main checkout (test_agent_merge.CleanCheckout) from that checkout, with the fake `gh` of
test_agent_merge.py, never from this repository's own checkout, whose git directory a CI
checkout fills with `includeIf.*` keys.

Run: python3 -m unittest discover -s .agents/policy/tests -v
"""
import json
import os
import subprocess
import unittest
from datetime import datetime, timedelta, timezone

# The Grok adapter run in process judges the template's rules, never a project's file (#1314).
from policy_isolation import setUpModule  # noqa: F401
from script_harness import copy_of_fixture

# The module, not its classes: a TestCase imported here would run its tests twice.
import test_agent_merge as merge

SPRINT, TICKET = merge.SPRINT, merge.TICKET
CHANGELOG = "docs/sprint-1-changelog"


def git(checkout, *args):
    return subprocess.run(["git", *args], cwd=checkout.work, capture_output=True, text=True,
                          env={**os.environ, **merge.GIT_ENV}, check=True,
                          timeout=30).stdout.strip()


def jsonl(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")


class MergeIntegrityTest(unittest.TestCase):
    run_helper = merge.AgentMergeTest.run_helper

    def checkout(self):
        # Built once per class and copied for each test.
        return merge.CleanCheckout.copied_to(copy_of_fixture(self, merge.CleanCheckout))

    def run_from(self, checkout, data=None, config=merge.CONFIG, *extra):
        return self.run_helper(data or merge.scenario(), config, *extra, cwd=checkout.work)

    def assert_refused(self, checkout, *reasons, data=None, config=merge.CONFIG):
        """A real run (no --dry-run) refuses at gate `integrity`, naming each of `reasons`, and
        never calls `gh pr merge`."""
        result, calls = self.run_from(checkout, data, config)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("REFUSED integrity:", result.stdout)
        for reason in reasons:
            self.assertIn(reason, result.stdout)
        self.assertFalse(any(c[:2] == ["pr", "merge"] for c in calls), "merged despite refusal")
        return result

    # ---- AC4: a clean state at E merges, as before ------------------------------------------

    def test_a_clean_main_checkout_at_e_passes_and_merges(self):
        checkout = self.checkout()
        result, calls = self.run_from(checkout)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        tip = git(checkout, "rev-parse", "HEAD")
        self.assertIn(f"PASS    integrity: the main checkout {checkout.work} is on {SPRINT} at "
                      f"E {tip[:12]}", result.stdout)
        self.assertIn(["pr", "merge", "12", "--merge", "--match-head-commit", merge.HEAD], calls)

    def test_a_dry_run_reports_the_gate_and_merges_nothing(self):
        result, calls = self.run_from(self.checkout(), None, merge.CONFIG, "--dry-run")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("PASS    integrity:", result.stdout)
        self.assertFalse(any(c[:2] == ["pr", "merge"] for c in calls))

    # ---- AC1: each finding of checks (a) to (d) refuses, naming it --------------------------

    def test_a_planted_hook_refuses(self):
        # Check (a).
        checkout = self.checkout()
        hook = checkout.work / ".git" / "hooks" / "post-merge"
        hook.write_text("#!/bin/sh\necho planted\n")
        hook.chmod(0o755)
        self.assert_refused(checkout, "post-merge")

    def test_a_program_key_in_the_git_config_refuses(self):
        # Check (b).
        checkout = self.checkout()
        config = checkout.work / ".git" / "config"
        config.write_text(config.read_text() + "[core]\n\tfsmonitor = /tmp/planted\n")
        self.assert_refused(checkout, "core.fsmonitor")

    def test_a_changed_script_in_the_main_checkout_refuses(self):
        # Check (c): a tracked file under scripts/ that differs from its blob at E.
        checkout = self.checkout()
        (checkout.work / "scripts" / "tool.py").write_text("print('planted')\n")
        self.assert_refused(checkout, "scripts/tool.py")

    def test_an_untracked_file_under_a_code_directory_refuses(self):
        # Check (c): a module added beside the helpers shadows an import.
        checkout = self.checkout()
        (checkout.work / "scripts" / "json.py").write_text("planted = True\n")
        self.assert_refused(checkout, "scripts/json.py")

    def test_a_main_checkout_behind_e_refuses_naming_the_pull(self):
        # Check (c): HEAD must be E itself; the Lead's pull puts it there.
        checkout = self.checkout()
        before = git(checkout, "rev-parse", "HEAD")
        (checkout.work / "notes.md").write_text("later\n")
        git(checkout, "add", "notes.md")
        git(checkout, "commit", "-q", "-m", "docs: later")
        git(checkout, "push", "-q", "origin", SPRINT)
        tip = git(checkout, "rev-parse", "HEAD")
        git(checkout, "reset", "-q", "--hard", before)
        result = self.assert_refused(checkout, before, tip)
        self.assertNotIn("next:", result.stdout)
        dry, _ = self.run_from(checkout, None, merge.CONFIG, "--dry-run")
        self.assertIn(f"next: git --no-replace-objects pull --ff-only origin {SPRINT}",
                      dry.stdout)

    def test_a_role_launched_while_a_subagent_ran_refuses(self):
        # Check (d): a launch after the SubagentStart of a subagent with no recorded end.
        checkout = self.checkout()
        start = datetime.now(timezone.utc) + timedelta(seconds=5)
        jsonl(checkout.work / ".agents" / "state" / "agent_records.jsonl", [
            {"record": "session", "event": "start", "runtime": "claude", "agent_id": "a1b2",
             "agent_type": "implementer", "time": start.isoformat()}])
        jsonl(checkout.work / ".git" / "agents" / "launches.jsonl", [
            {"id": "cdcdcdcd", "role": "reviewer",
             "time": (start + timedelta(seconds=30)).isoformat()}])
        self.assert_refused(checkout, "launch cdcdcdcd (reviewer)", "a1b2 (implementer)")

    def test_a_subagent_of_an_earlier_sprint_does_not_count(self):
        # Check (d) reads rows since the sprint's start, the first line of its reflog.
        checkout = self.checkout()
        start = datetime(2026, 1, 1, tzinfo=timezone.utc)
        jsonl(checkout.work / ".agents" / "state" / "agent_records.jsonl", [
            {"record": "session", "event": "start", "runtime": "claude", "agent_id": "a1b2",
             "agent_type": "implementer", "time": start.isoformat()}])
        jsonl(checkout.work / ".git" / "agents" / "launches.jsonl", [
            {"id": "cdcdcdcd", "role": "reviewer",
             "time": (start + timedelta(seconds=30)).isoformat()}])
        result, calls = self.run_from(checkout)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(any(c[:2] == ["pr", "merge"] for c in calls))

    # ---- AC2: the main checkout must hold the branch the Lead's code comes from -------------

    def test_a_main_checkout_on_a_ticket_branch_refuses_naming_the_switch(self):
        checkout = self.checkout()
        git(checkout, "switch", "-q", "-c", TICKET)
        self.assert_refused(checkout, f"on {TICKET}",
                            f"git -C {checkout.work} switch {SPRINT}")

    def test_a_detached_main_checkout_refuses_naming_the_switch(self):
        checkout = self.checkout()
        git(checkout, "switch", "-q", "--detach")
        result = self.assert_refused(checkout, "detached",
                                     f"git -C {checkout.work} switch {SPRINT}")
        self.assertNotIn("PASS    integrity", result.stdout)

    def test_a_changelog_pr_needs_its_base_sprint_branch(self):
        checkout = self.checkout()
        git(checkout, "switch", "-q", "-c", TICKET)
        data = merge.scenario([merge.changed("CHANGELOG.md", 10, 0)],
                              pr={"headRefName": CHANGELOG})
        self.assert_refused(checkout, f"git -C {checkout.work} switch {SPRINT}", data=data)

    def test_a_sprint_pr_into_a_prototype_needs_its_head_sprint_branch(self):
        checkout = self.checkout()
        data = merge.scenario(pr=merge.SPRINT_INTO_PROTO)
        result, calls = self.run_from(checkout, data, merge.PROTOTYPE)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(f"PASS    integrity: the main checkout {checkout.work} is on {SPRINT}",
                      result.stdout)
        # On the prototype branch, the PR's base, it refuses and names the head sprint branch.
        git(checkout, "switch", "-q", "-c", "proto/offline-demo")
        self.assert_refused(checkout, "on proto/offline-demo",
                            f"git -C {checkout.work} switch {SPRINT}",
                            data=data, config=merge.PROTOTYPE)

    # ---- AC3: no answer from origin refuses (fail closed) -----------------------------------

    def test_a_failing_ls_remote_refuses(self):
        checkout = self.checkout()
        git(checkout, "remote", "set-url", "origin", str(checkout.work.parent / "gone.git"))
        self.assert_refused(checkout, "ls-remote", "fails closed")

    def test_a_remote_without_the_sprint_branch_refuses(self):
        checkout = self.checkout()
        git(checkout, "push", "-q", "origin", f":refs/heads/{SPRINT}")
        self.assert_refused(checkout, f"refs/heads/{SPRINT}")

    def test_a_directory_outside_any_repository_refuses(self):
        outside = merge.Path(merge.tempfile.mkdtemp())
        self.addCleanup(merge.shutil.rmtree, outside)
        result, calls = self.run_helper(merge.scenario(), merge.CONFIG, cwd=outside)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("REFUSED integrity:", result.stdout)
        self.assertFalse(any(c[:2] == ["pr", "merge"] for c in calls))

    def test_a_pointer_to_another_main_checkout_refuses(self):
        # A `.git` file at the working directory's top names a clean checkout at E that is not
        # the one holding the helper: the gate checks only the helper's own checkout.
        checkout, other = self.checkout(), self.checkout()
        pointer = merge.Path(merge.tempfile.mkdtemp()).resolve()
        self.addCleanup(merge.shutil.rmtree, pointer)
        (pointer / ".git").write_text(f"gitdir: {other.work / '.git'}\n")
        result, calls = self.run_helper(merge.scenario(), merge.CONFIG, cwd=pointer,
                                        helper=checkout.work / "scripts" / "agent_merge.py")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("REFUSED integrity:", result.stdout)
        self.assertIn(str(other.work), result.stdout)
        self.assertIn(str(checkout.work), result.stdout)
        self.assertFalse(any(c[:2] == ["pr", "merge"] for c in calls), "merged despite refusal")


if __name__ == "__main__":
    unittest.main()
