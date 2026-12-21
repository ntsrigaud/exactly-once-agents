"""Tests for scripts/governance_check.py, the ruleset drift check (template ADR 0008).

A fake `gh` on PATH serves canned branch rules, rulesets, and repository settings, so each
delivery mode's expectations can be checked without GitHub.

Run: python3 -m unittest discover -s .agents/policy/tests -v
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

from python_fake import write_python_fake
from script_harness import run_script

REPO_ROOT = Path(__file__).resolve().parents[3]
CHECK = REPO_ROOT / "scripts" / "governance_check.py"
SPRINT, PROTO = "feat/sprint-0-governance-check", "proto/governance-check"

FAKE_GH = textwrap.dedent('''\
    import json, os, sys
    args = sys.argv[1:]
    scenario = json.load(open(os.environ["FAKE_GH_SCENARIO"]))
    prefix = "repos/{owner}/{repo}"
    if args[0] != "api" or not args[1].startswith(prefix):
        sys.exit("fake gh: unexpected call " + " ".join(args))
    path = args[1][len(prefix):]
    if path == "":
        print(json.dumps(scenario["repo"]))
    elif path.startswith("/rules/branches/"):
        found = scenario["rules"].get(path[len("/rules/branches/"):], [])
        if found is None:
            sys.exit("gh: Upgrade to GitHub Pro or make this repository public (HTTP 403)")
        print(json.dumps(found))
    elif path.startswith("/rulesets/"):
        print(json.dumps({"current_user_can_bypass": scenario["bypass"][path[len("/rulesets/"):]]}))
    else:
        sys.exit("fake gh: unexpected path " + path)
''')

PROTECTED = ["deletion", "non_fast_forward", "required_signatures", "update", "pull_request",
             "required_status_checks"]
SPRINT_RULES = ["non_fast_forward", "required_signatures", "pull_request", "required_status_checks"]


def rules(types, ruleset_id=1):
    return [{"type": t, "ruleset_id": ruleset_id} for t in types]


def github(mode="supervised", **overrides):
    sprint = SPRINT_RULES + (["update"] if mode == "supervised" else [])
    data = {
        "repo": {"allow_merge_commit": True, "allow_squash_merge": False,
                 "allow_rebase_merge": False},
        "rules": {"main": rules(PROTECTED), "dev": rules(PROTECTED), SPRINT: rules(sprint, 2),
                  PROTO: rules(SPRINT_RULES, 3) if mode == "prototype" else []},
        "bypass": {"1": "never", "2": "never", "3": "never"},
    }
    for key, value in overrides.items():
        data[key] = {**data[key], **value}
    return data


class GovernanceCheckTest(unittest.TestCase):
    def run_check(self, data, config, *args, in_process=True):
        """Run the check; in process (script_harness) unless `in_process` is False."""
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        (tmp / "bin").mkdir()
        write_python_fake(tmp / "bin" / "gh", FAKE_GH)
        (tmp / "scenario.json").write_text(json.dumps(data))
        (tmp / "config.json").write_text(json.dumps(config))
        env = {**os.environ, "PATH": f"{tmp / 'bin'}{os.pathsep}{os.environ['PATH']}",
               "FAKE_GH_SCENARIO": str(tmp / "scenario.json")}
        if in_process:
            return run_script(CHECK, ["--config", str(tmp / "config.json"), *args], env=env)
        return subprocess.run(
            [sys.executable, str(CHECK), "--config", str(tmp / "config.json"), *args],
            env=env, capture_output=True, text=True, timeout=60, check=False)

    def assert_drift(self, data, config, *expected, args=()):
        result = self.run_check(data, config, *args)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        for text in expected:
            self.assertIn(text, result.stdout)

    def test_each_mode_passes_with_its_rulesets(self):
        for mode in ("supervised", "delegated", "prototype"):
            with self.subTest(mode=mode):
                # A real interpreter and a real `gh` process, end to end.
                result = self.run_check(github(mode), {"delivery_mode": mode}, "--agent",
                                        in_process=False)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertNotIn("FAIL", result.stdout)

    def test_dev_must_be_restricted_to_the_maintainer(self):
        dev = rules([t for t in PROTECTED if t != "update"])
        self.assert_drift(github("delegated", rules={"dev": dev}), {"delivery_mode": "delegated"},
                          "FAIL  dev", "update")

    def test_sprint_branches_follow_the_mode(self):
        self.assert_drift(github("supervised", rules={SPRINT: rules(SPRINT_RULES, 2)}),
                          {"delivery_mode": "supervised"}, f"FAIL  {SPRINT}", "update")
        self.assert_drift(github("delegated", rules={SPRINT: rules(SPRINT_RULES + ["update"], 2)}),
                          {"delivery_mode": "delegated"}, f"FAIL  {SPRINT}", "blocks agent merges")

    def test_restricted_updates_name_the_ruleset_to_apply(self):
        data = github("delegated", rules={SPRINT: rules(SPRINT_RULES + ["update"], 2)})
        self.assert_drift(data, {"delivery_mode": "delegated"},
                          ".agents/rulesets/sprint-branches.json", "Step 5c")

    def test_prototype_branches_must_not_restrict_updates(self):
        # Prototype mode delegates sprint merges into proto/<name>.
        proto = rules(SPRINT_RULES + ["update"], 3)
        self.assert_drift(github("prototype", rules={PROTO: proto}),
                          {"delivery_mode": "prototype"}, f"FAIL  {PROTO}",
                          "blocks agent merges", ".agents/rulesets/prototype-branches.json")

    def test_the_merge_helper_shares_the_expectations(self):
        # One implementation of the per-mode rules (ticket 10.1): both scripts import it.
        for script in ("governance_check.py", "agent_merge.py"):
            with self.subTest(script=script):
                text = (REPO_ROOT / "scripts" / script).read_text(encoding="utf-8")
                self.assertRegex(text, r"from lib\.branches import \([^)]*expected_rules")
                self.assertNotIn('"update"', text)

    def test_prototype_mode_needs_protected_prototype_branches(self):
        self.assert_drift(github("prototype", rules={PROTO: []}), {"delivery_mode": "prototype"},
                          f"FAIL  {PROTO}", "pull_request")

    def test_merge_methods_other_than_merge_commits_are_drift(self):
        self.assert_drift(github(repo={"allow_squash_merge": True}), {}, "FAIL  repository",
                          "squash")

    def test_signed_commits_are_required_when_configured(self):
        unsigned = rules([t for t in PROTECTED if t != "required_signatures"])
        data = github(rules={"main": unsigned})
        self.assertEqual(self.run_check(data, {}).returncode, 0)
        self.assert_drift(data, {"require_signed_commits": True}, "FAIL  main",
                          "required_signatures")

    def test_the_agent_identity_must_not_bypass(self):
        self.assert_drift(github("delegated", bypass={"1": "pull_requests_only"}), {"delivery_mode": "delegated"},
                          "FAIL  main", "can bypass", args=("--agent",))
        result = self.run_check(github("delegated", bypass={"1": "pull_requests_only"}),
                                {"delivery_mode": "delegated"})
        self.assertEqual(result.returncode, 0, result.stdout)

    def test_a_plan_without_rulesets_checks_only_the_merge_methods(self):
        # #226: GitHub Free answers rules/branches with HTTP 403 on a private repository.
        data = github("delegated", rules={"main": None, "dev": None, SPRINT: None})
        config = {"delivery_mode": "delegated", "rulesets": "unavailable"}
        for args in ((), ("--agent",)):
            with self.subTest(args=args):
                result = self.run_check(data, config, *args)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn("KNOWN GAP rules:", result.stdout)
                self.assertIn("PASS  repository", result.stdout)
                self.assertNotIn("FAIL", result.stdout)
                self.assertNotIn(f"PASS  {SPRINT}", result.stdout)
        drift = github("delegated", rules={"main": None}, repo={"allow_squash_merge": True})
        self.assert_drift(drift, config, "KNOWN GAP rules:", "FAIL  repository", "squash",
                          "repository settings")

    def test_rulesets_available_or_absent_reads_the_rules(self):
        dev = rules([t for t in PROTECTED if t != "update"])
        for config in ({"delivery_mode": "delegated"},
                       {"delivery_mode": "delegated", "rulesets": "available"}):
            with self.subTest(config=config):
                self.assert_drift(github("delegated", rules={"dev": dev}), config, "FAIL  dev")
                self.assertNotIn("KNOWN GAP", self.run_check(github("delegated"), config).stdout)

    def test_an_unknown_rulesets_value_is_an_error(self):
        for value in ("none", True, None):
            with self.subTest(value=value):
                result = self.run_check(github(), {"rulesets": value})
                self.assertEqual(result.returncode, 2)
                self.assertIn("unknown rulesets value", result.stderr)

    def test_an_unknown_mode_is_an_error(self):
        result = self.run_check(github(), {"delivery_mode": "autonomous"})
        self.assertEqual(result.returncode, 2)
        self.assertIn("delivery_mode", result.stderr)


if __name__ == "__main__":
    unittest.main()
