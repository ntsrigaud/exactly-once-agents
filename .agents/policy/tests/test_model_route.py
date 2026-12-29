"""Tests for scripts/model_route.py, which picks a delegated unit's model tier (#717).

A fake `gh` on PATH answers `gh issue view <n> --json body` and `gh pr view <n> --json ...` from
a scenario file, so each guardrail runs without GitHub. The `rereview` tests build a real
repository (a bare remote, a sprint branch and a ticket branch), since the router asks
`scripts/review_delta.py` whether the head carries the reviewed patch. Each test writes its own
`.agents/config.json` and passes it with `--config`. The risk floor tests (#1139) add
`risk_paths` and `risk_floor`, and the `--check-config` ones stage files in a scratch repository.

Run: python3 -m unittest discover -s .agents/policy/tests -p 'test_model_route.py' -v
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
from unittest import mock

from python_fake import write_python_fake
from script_harness import QUIET_GIT, bare_push_target, copy_of_fixture, run_script

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "scripts" / "model_route.py"
sys.path.insert(0, str(REPO_ROOT / "scripts"))
import model_route  # noqa: E402
# Template-only: the installer never ships the migrations table, and a project's
# .agents/config.json is its own, so the tests of the template's config skip there.
TEMPLATE = (REPO_ROOT / "scripts" / "install_migrations.json").exists()
PROJECT_CONFIG = ("a project's .agents/config.json is its own: the template's values are "
                  "checked in the template repository (scripts/install_migrations.json)")
SPRINT = "feat/sprint-1-demo"
TICKET = "feat/ticket-1.1-thing"

FAKE_GH = textwrap.dedent('''\
    import json, os, sys
    args = sys.argv[1:]
    with open(os.environ["FAKE_GH_LOG"], "a") as f:
        f.write(json.dumps(args) + "\\n")
    scenario = json.load(open(os.environ["FAKE_GH_SCENARIO"]))
    issues = scenario.get("issues") or {}
    if args[:2] == ["issue", "view"] and args[2] in issues:
        print(json.dumps({"body": issues[args[2]]}))
    elif args[:2] == ["issue", "view"] and scenario.get("issue") is not None:
        print(json.dumps(scenario["issue"]))
    elif args[:2] == ["pr", "view"] and scenario.get("pr") is not None:
        print(json.dumps(scenario["pr"]))
    else:
        sys.exit("fake gh: HTTP 404 for " + " ".join(args))
''')

UNITS = {
    "research": {"tier": "balanced", "effort": "medium"},
    "implement": {"tier": "default", "effort": "high"},
    "review": {"tier": "default", "effort": "high"},
    "fix": {"tier": "default", "effort": "medium"},
    "rereview": {"tier": "default", "effort": "medium"},
    "rebase": {"tier": "fast", "effort": "low", "max_turns": 30},
    "integrate": {"tier": "default", "effort": "medium"},
    "verify": {"tier": "fast", "effort": "low", "max_turns": 30},
}

SMALL_ISSUE = "## Plan note\n- **Owns**: `scripts/thing.py` and its tests.\n"
PROTECTED_ISSUE = "## Plan note\n- **Owns**: `.agents/config.json` (`thing` key).\n"
FEATURELESS_ISSUE = "## Scope\nSomething to do.\n"

PASSED = {"__typename": "CheckRun", "name": "Universal Quality Gate", "status": "COMPLETED",
          "conclusion": "SUCCESS"}
FAILED = dict(PASSED, conclusion="FAILURE")
SUBSTANTIVE = "1. scripts/thing.py:3: the loop never ends; bound it.\n"
CHECK_ONLY = "Findings: none.\nThe check `Universal Quality Gate` failed.\n"


def verdict(kind, head, findings=SUBSTANTIVE, when="2026-11-15T10:00:00Z"):
    body = f"{findings}\nREVIEW-VERDICT: {kind}\nREVIEWED-HEAD: {head}\n"
    return {"createdAt": when, "body": body}


def routing(**fields):
    """An enabled model_routing block with the test table, overridden by `fields`."""
    block = {"enabled": True, "tiers": ["fast", "balanced", "default", "frontier"],
             "max_tier": "default",
             "thresholds": {"small_max_files": 3, "large_min_lines": 300},
             "units": json.loads(json.dumps(UNITS))}
    block.update(fields)
    return block


class RouterCase(unittest.TestCase):
    """The router against a fake `gh`: the fixture and helpers the router tests share."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.tmp)
        (self.tmp / "bin").mkdir()
        write_python_fake(self.tmp / "bin" / "gh", FAKE_GH)
        self.env = dict(os.environ, FAKE_GH_LOG=str(self.tmp / "gh.log"),
                        FAKE_GH_SCENARIO=str(self.tmp / "scenario.json"))
        self.env["PATH"] = f"{self.tmp / 'bin'}{os.pathsep}{self.env['PATH']}"
        # Route records (#1140) go to a scratch file, never to the main checkout's.
        self.records = self.tmp / "records.jsonl"
        self.env["AGENT_RECORDS_FILE"] = str(self.records)
        self.config_path = self.tmp / "config.json"
        self.config({"max_review_iterations": 3, "protected_paths": [".agents/"]})
        self.scenario()

    def config(self, config):
        self.config_path.write_text(json.dumps(config))

    def enable(self, **fields):
        config = json.loads(self.config_path.read_text())
        config["model_routing"] = routing(**fields)
        self.config(config)

    def unit(self, name, **fields):
        config = json.loads(self.config_path.read_text())
        config["model_routing"]["units"][name].update(fields)
        self.config(config)

    def scenario(self, issue=None, pr=None, issues=None):
        """`issue` answers every issue number; `issues` maps a number to its own body."""
        (self.tmp / "scenario.json").write_text(json.dumps(
            {"issue": None if issue is None else {"body": issue}, "pr": pr,
             "issues": issues or {}}))

    def route(self, *args, cwd=None):
        return run_script(SCRIPT, [*args, "--config", str(self.config_path)], env=self.env,
                          cwd=cwd or self.tmp)

    def routed(self, *args, cwd=None):
        """{tier, effort, reason, ...} of a run that must exit 0."""
        result = self.route(*args, cwd=cwd)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        fields = {}
        for line in result.stdout.splitlines():
            key, _, value = line.partition(": ")
            fields[key] = value
        return fields

    def gh_calls(self):
        log = self.tmp / "gh.log"
        return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []

    def pr(self, files=(("scripts/thing.py", 20, 2),), comments=(), checks=(PASSED,),
           head="a" * 40):
        return {"baseRefName": SPRINT, "headRefOid": head,
                "files": [{"path": p, "additions": a, "deletions": d} for p, a, d in files],
                "comments": list(comments), "reviews": [], "statusCheckRollup": list(checks)}


class RouterTest(RouterCase):
    """The router against a fake `gh`, one test per guardrail."""

    # --- disabled -----------------------------------------------------------------------

    def test_an_absent_key_prints_default_without_reading_github(self):
        fields = self.routed("--unit", "implement", "--issue", "717")
        self.assertEqual(fields["tier"], "default")
        self.assertIn("model_routing", fields["reason"])
        self.assertEqual(self.gh_calls(), [])

    def test_a_disabled_key_prints_default(self):
        self.enable(enabled=False)
        self.unit("implement", tier="fast")
        fields = self.routed("--unit", "implement", "--issue", "717")
        self.assertEqual(fields["tier"], "default")
        self.assertIn("disabled", fields["reason"])
        self.assertEqual(self.gh_calls(), [])

    def test_a_missing_config_file_prints_default(self):
        self.config_path.unlink()
        self.assertEqual(self.routed("--unit", "review", "--pr", "9")["tier"], "default")

    def test_the_script_runs_as_a_real_process(self):
        result = subprocess.run([sys.executable, str(SCRIPT), "--unit", "implement", "--issue",
                                 "717", "--config", str(self.config_path)], env=self.env,
                                capture_output=True, text=True, timeout=60, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("tier: default", result.stdout.splitlines())

    # --- usage ---------------------------------------------------------------------------

    def test_usage_errors_exit_2(self):
        for args in (("--unit", "implement"),
                     ("--unit", "implement", "--issue", "1", "--pr", "2"),
                     ("--unit", "deploy", "--issue", "1"),
                     ("--unit", "review", "--pr", "x"),
                     ("--unit", "review", "--pr", "2", "--implemented-tier", "huge")):
            with self.subTest(args=args):
                self.assertEqual(self.route(*args).returncode, 2)

    def test_a_github_failure_exits_1(self):
        self.enable()
        result = self.route("--unit", "implement", "--issue", "404")
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("model_route:", result.stderr)

    # --- the unit table and the cap ------------------------------------------------------

    def test_the_unit_table_sets_tier_effort_and_turns(self):
        self.enable()
        self.scenario(issue=FEATURELESS_ISSUE)
        fields = self.routed("--unit", "research", "--issue", "717")
        self.assertEqual((fields["tier"], fields["effort"]), ("balanced", "medium"))
        self.assertNotIn("turns", fields)
        self.scenario(pr=self.pr())
        fields = self.routed("--unit", "rebase", "--pr", "9")
        self.assertEqual((fields["tier"], fields["effort"], fields["turns"]), ("fast", "low", "30"))
        self.assertIn("checked by a script", fields["reason"])

    def test_implement_takes_a_200_turn_budget_from_the_defaults(self):
        # #936, template ADR 0067: a ticket needs about 160 to 200 turns. The config table
        # (as in the template's .agents/config.json) names no max_turns for implement, so the
        # default applies, and the router prints it.
        self.enable()
        self.scenario(issue=FEATURELESS_ISSUE)
        fields = self.routed("--unit", "implement", "--issue", "717")
        self.assertEqual(fields["turns"], "200")
        self.unit("implement", max_turns=150)
        self.assertEqual(self.routed("--unit", "implement", "--issue", "717")["turns"], "150")

    def test_an_unknown_tier_falls_back_to_max_tier(self):
        self.enable()
        self.unit("research", tier="turbo")
        self.scenario(issue=FEATURELESS_ISSUE)
        fields = self.routed("--unit", "research", "--issue", "717")
        self.assertEqual(fields["tier"], "default")
        self.assertIn("falls back to max_tier", fields["reason"])
        self.assertIn("turbo", fields["reason"])

    def test_a_tier_above_max_tier_falls_back_to_max_tier(self):
        self.enable(max_tier="balanced")
        self.scenario(issue=FEATURELESS_ISSUE)
        fields = self.routed("--unit", "implement", "--issue", "717")
        self.assertEqual(fields["tier"], "balanced")
        self.assertIn("above max_tier balanced", fields["reason"])
        self.assertIn("falls back to max_tier", fields["reason"])

    def test_an_unconfigured_tier_falls_back_to_max_tier(self):
        self.enable(tiers=["fast", "default"])
        self.scenario(issue=FEATURELESS_ISSUE)
        fields = self.routed("--unit", "research", "--issue", "717")
        self.assertEqual(fields["tier"], "default")
        self.assertIn("falls back to max_tier", fields["reason"])

    def test_an_unknown_max_tier_caps_at_default(self):
        self.enable(max_tier="ultra")
        self.unit("implement", tier="frontier")
        self.scenario(issue=FEATURELESS_ISSUE)
        fields = self.routed("--unit", "implement", "--issue", "717")
        self.assertEqual(fields["tier"], "default")
        self.assertIn("max_tier", fields["reason"])

    # --- ticket size ----------------------------------------------------------------------

    def test_a_small_ticket_without_protected_paths_steps_down(self):
        self.enable()
        self.scenario(issue=SMALL_ISSUE)
        fields = self.routed("--unit", "implement", "--issue", "717")
        self.assertEqual(fields["tier"], "balanced")
        self.assertIn("small", fields["reason"])

    def test_a_large_pr_steps_up_within_the_cap(self):
        self.enable(max_tier="frontier")
        self.scenario(pr=self.pr(files=(("scripts/thing.py", 280, 40),
                                        ("tests/test_thing.py", 500, 0))))
        fields = self.routed("--unit", "review", "--pr", "9")
        self.assertEqual(fields["tier"], "frontier")
        self.assertIn("320 production lines", fields["reason"])

    # --- guardrail: protected paths -------------------------------------------------------

    def test_a_protected_path_keeps_implement_and_review_at_default(self):
        self.enable()
        self.unit("implement", tier="balanced")
        self.unit("review", tier="fast")
        self.scenario(issue=PROTECTED_ISSUE)
        for unit in ("implement", "review"):
            with self.subTest(unit=unit):
                fields = self.routed("--unit", unit, "--issue", "717")
                self.assertEqual(fields["tier"], "default")
                self.assertIn("protected path", fields["reason"])

    def test_a_protected_changed_file_keeps_a_pr_review_at_default(self):
        self.enable()
        self.unit("review", tier="balanced")
        self.scenario(pr=self.pr(files=((".agents/config.json", 3, 1),)))
        fields = self.routed("--unit", "review", "--pr", "9")
        self.assertEqual(fields["tier"], "default")
        self.assertIn("protected path", fields["reason"])

    def test_the_plan_note_protected_line_counts(self):
        self.enable()
        self.scenario(issue=SMALL_ISSUE + "- **Protected paths**: yes (`CODEOWNERS`).\n")
        self.assertEqual(self.routed("--unit", "implement", "--issue", "717")["tier"], "default")

    # --- guardrail: review never below the implemented tier --------------------------------

    def test_a_review_is_never_below_the_implemented_tier(self):
        self.enable()
        self.unit("review", tier="balanced")
        self.scenario(pr=self.pr())
        fields = self.routed("--unit", "review", "--pr", "9", "--implemented-tier", "default")
        self.assertEqual(fields["tier"], "default")
        self.assertIn("implemented-tier", fields["reason"])

    def test_the_implemented_tier_floor_stays_under_the_cap(self):
        self.enable()
        self.scenario(pr=self.pr())
        fields = self.routed("--unit", "review", "--pr", "9", "--implemented-tier", "frontier")
        self.assertEqual(fields["tier"], "default")

    # --- guardrail: review never below the ticket's implement tier (#1175) -----------------

    def test_integrate_and_rereview_default_to_the_default_tier(self):
        for unit in ("integrate", "rereview"):
            with self.subTest(unit=unit):
                self.assertEqual(model_route.DEFAULT_UNITS[unit]["tier"], "default")
        # A config without a unit table routes by the script's defaults.
        config = json.loads(self.config_path.read_text())
        config["model_routing"] = {"enabled": True}
        self.config(config)
        self.scenario(issue=FEATURELESS_ISSUE)
        fields = self.routed("--unit", "integrate", "--issue", "717")
        self.assertEqual((fields["tier"], fields["effort"]), ("default", "medium"))

    @unittest.skipUnless(TEMPLATE, PROJECT_CONFIG)
    def test_the_template_config_routes_integrate_and_rereview_to_default(self):
        config = json.loads((REPO_ROOT / ".agents" / "config.json").read_text(encoding="utf-8"))
        units = config["model_routing"]["units"]
        for unit in ("integrate", "rereview"):
            with self.subTest(unit=unit):
                self.assertEqual(units[unit]["tier"], "default")
        # No review unit of the template sits below its implement unit.
        order = model_route.ORDER
        for unit in ("review", "rereview"):
            self.assertGreaterEqual(order.index(units[unit]["tier"]),
                                    order.index(units["implement"]["tier"]))

    def test_a_review_without_the_implemented_tier_is_never_below_the_implement_tier(self):
        # A unit table that puts the review below the implementer, and no --implemented-tier:
        # the ticket's implement tier is the floor.
        self.enable()
        self.unit("review", tier="fast")
        self.scenario(issue=FEATURELESS_ISSUE)
        fields = self.routed("--unit", "review", "--issue", "717")
        self.assertEqual(fields["tier"], "default")
        self.assertIn("implement-tier guardrail", fields["reason"])
        self.assertIn("(default)", fields["reason"])

    def test_the_implement_tier_floor_follows_the_implement_unit_and_the_cap(self):
        self.enable(max_tier="frontier")
        self.unit("implement", tier="frontier")
        self.scenario(issue=FEATURELESS_ISSUE)
        self.assertEqual(self.routed("--unit", "review", "--issue", "717")["tier"], "frontier")
        self.enable(max_tier="balanced")
        self.unit("review", tier="fast")
        self.assertEqual(self.routed("--unit", "review", "--issue", "717")["tier"], "balanced")

    def test_a_large_ticket_raises_the_implement_tier_floor(self):
        # implement steps up on a large ticket, so the floor of its review does too.
        self.enable(max_tier="frontier")
        self.unit("review", tier="fast")
        self.scenario(pr=self.pr(files=(("scripts/thing.py", 280, 40),)))
        fields = self.routed("--unit", "review", "--pr", "9")
        self.assertEqual(fields["tier"], "frontier")
        self.assertIn("implement-tier guardrail", fields["reason"])

    def test_a_given_implemented_tier_is_the_floor_instead(self):
        # The Lead names the tier that wrote the head: that one is the ticket's implement tier.
        self.enable()
        self.unit("review", tier="balanced")
        self.scenario(issue=FEATURELESS_ISSUE)
        fields = self.routed("--unit", "review", "--issue", "717", "--implemented-tier",
                             "balanced")
        self.assertEqual(fields["tier"], "balanced")
        self.assertNotIn("implement-tier guardrail", fields["reason"])

    def test_a_review_at_or_above_the_implement_tier_names_no_guardrail(self):
        self.enable()
        self.scenario(issue=FEATURELESS_ISSUE)
        fields = self.routed("--unit", "review", "--issue", "717")
        self.assertEqual(fields["tier"], "default")
        self.assertNotIn("implement-tier guardrail", fields["reason"])

    # --- guardrail: sticky escalation ----------------------------------------------------

    def test_a_substantive_changes_keeps_the_ticket_escalated(self):
        self.enable(max_tier="frontier")
        self.scenario(pr=self.pr(comments=[verdict("CHANGES", "a" * 40)]))
        fields = self.routed("--unit", "fix", "--pr", "9")
        self.assertEqual(fields["tier"], "frontier")
        self.assertIn("escalated", fields["reason"])

    def test_a_changes_for_a_failed_check_only_is_not_substantive(self):
        self.enable(max_tier="frontier")
        self.scenario(pr=self.pr(comments=[verdict("CHANGES", "a" * 40, CHECK_ONLY)]))
        fields = self.routed("--unit", "fix", "--pr", "9")
        self.assertEqual(fields["tier"], "default")
        self.assertNotIn("escalated", fields["reason"])

    # --- guardrail: the last round before the cap -----------------------------------------

    def three_changes(self):
        return self.pr(comments=[verdict("CHANGES", "a" * 40, when=f"2026-11-1{n}T10:00:00Z")
                                 for n in range(3)])

    def test_the_last_round_routes_to_frontier(self):
        self.enable(max_tier="frontier")
        self.scenario(pr=self.three_changes())
        fields = self.routed("--unit", "fix", "--pr", "9")
        self.assertEqual(fields["tier"], "frontier")
        self.assertIn("last round before the cap", fields["reason"])

    def test_the_last_round_with_frontier_above_the_cap_is_max_tier_with_high_effort(self):
        self.enable()
        self.scenario(pr=self.three_changes())
        fields = self.routed("--unit", "fix", "--pr", "9")
        self.assertEqual((fields["tier"], fields["effort"]), ("default", "high"))
        self.assertIn("last round before the cap", fields["reason"])
        self.assertIn("frontier is above max_tier", fields["reason"])

    def test_the_last_round_without_a_frontier_tier_is_max_tier_with_high_effort(self):
        self.enable(tiers=["fast", "balanced", "default"], max_tier="default")
        self.scenario(pr=self.three_changes())
        fields = self.routed("--unit", "fix", "--pr", "9")
        self.assertEqual((fields["tier"], fields["effort"]), ("default", "high"))
        self.assertIn("frontier is not configured", fields["reason"])

    def test_an_earlier_round_is_not_the_last(self):
        self.enable(max_tier="frontier")
        self.scenario(pr=self.pr(comments=[verdict("CHANGES", "a" * 40, CHECK_ONLY)]))
        fields = self.routed("--unit", "fix", "--pr", "9")
        self.assertNotIn("last round", fields["reason"])


RISK_PATHS = [{"glob": "config/idp/**", "domain": "idp-config"},
              {"glob": "src/secrets/*.py", "domain": "secrets"}]
IDP_ISSUE = ("## Plan note\n- **Owns**: `config/idp/a.yaml`, `config/idp/b.yaml`, "
             "`config/idp/c.yaml`, `config/idp/d.yaml`.\n")


class RiskFloorTest(RouterCase):
    """The risk floor (#1111, #1139): risk only raises a route, and a missing plan or
    implemented tier disables every step-down."""

    def risky(self, **fields):
        fields.setdefault("risk_floor", "default")
        self.enable(risk_paths=json.loads(json.dumps(RISK_PATHS)), **fields)

    # --- the floor from the plan -----------------------------------------------------------

    def test_a_risk_path_raises_implement_and_review_to_the_floor_with_high_effort(self):
        # A small ticket steps down on dev; owning a risk path keeps it at the floor.
        self.risky(thresholds={"small_max_files": 7, "large_min_lines": 300})
        self.unit("implement", effort="medium")
        self.scenario(issue=IDP_ISSUE)
        for args in (("--unit", "implement"), ("--unit", "review", "--implemented-tier",
                                                "balanced")):
            with self.subTest(args=args):
                fields = self.routed(*args, "--issue", "717")
                self.assertEqual((fields["tier"], fields["effort"]), ("default", "high"))
                self.assertIn("risk floor (idp-config)", fields["reason"])
                self.assertNotIn("one tier down", fields["reason"])

    def test_a_risky_fix_routes_at_the_floor_with_high_effort(self):
        self.risky()
        self.unit("fix", tier="balanced", effort="medium")
        self.scenario(issue=IDP_ISSUE,
                      pr=dict(self.pr(files=(("config/idp/a.yaml", 8, 2),)), body="Closes #717"))
        fields = self.routed("--unit", "fix", "--pr", "9")
        self.assertEqual((fields["tier"], fields["effort"]), ("default", "high"))
        self.assertIn("risk floor (idp-config)", fields["reason"])

    def test_a_risk_line_without_a_matching_path_is_risky(self):
        self.risky()
        self.scenario(issue=SMALL_ISSUE + "- **Risk**: authn, secrets\n")
        fields = self.routed("--unit", "implement", "--issue", "717")
        self.assertEqual((fields["tier"], fields["effort"]), ("default", "high"))
        self.assertIn("risk floor (authn, secrets)", fields["reason"])

    def test_without_risk_the_routes_match_today(self):
        self.risky()
        self.unit("implement", effort="medium")
        self.scenario(issue=SMALL_ISSUE)
        fields = self.routed("--unit", "implement", "--issue", "717")
        self.assertEqual((fields["tier"], fields["effort"]), ("balanced", "medium"))
        self.assertNotIn("risk", fields["reason"])
        self.assertNotIn("extra_review", fields)

    def test_the_floor_is_capped_at_max_tier_with_high_effort(self):
        self.risky(max_tier="balanced")
        self.unit("implement", tier="fast", effort="low")
        self.scenario(issue=IDP_ISSUE)
        fields = self.routed("--unit", "implement", "--issue", "717")
        self.assertEqual((fields["tier"], fields["effort"]), ("balanced", "high"))
        self.assertIn("risk at cap: effort high", fields["reason"])

    def test_a_floor_equal_to_max_tier_is_at_cap(self):
        self.risky()
        self.unit("implement", tier="fast", effort="low")
        self.scenario(issue=IDP_ISSUE)
        fields = self.routed("--unit", "implement", "--issue", "717")
        self.assertEqual((fields["tier"], fields["effort"]), ("default", "high"))
        self.assertIn("risk at cap: effort high", fields["reason"])

    def test_a_floor_below_max_tier_is_not_at_cap(self):
        self.risky(max_tier="frontier")
        self.scenario(issue=IDP_ISSUE)
        fields = self.routed("--unit", "implement", "--issue", "717")
        self.assertNotIn("risk at cap", fields["reason"])

    def test_the_floor_never_lowers_a_route(self):
        self.risky(max_tier="frontier", risk_floor="balanced")
        self.unit("implement", tier="frontier")
        self.scenario(issue=IDP_ISSUE)
        self.assertEqual(self.routed("--unit", "implement", "--issue", "717")["tier"],
                         "frontier")

    # --- the floor from the diff ------------------------------------------------------------

    def test_a_risk_path_in_the_diff_but_not_in_the_plan_raises_the_review(self):
        self.risky()
        self.unit("review", tier="balanced")
        self.scenario(issue=SMALL_ISSUE, pr=dict(
            self.pr(files=(("scripts/thing.py", 10, 0), ("src/secrets/key.py", 4, 0))),
            body="Closes #717"))
        fields = self.routed("--unit", "review", "--pr", "9", "--implemented-tier", "fast")
        self.assertEqual((fields["tier"], fields["effort"]), ("default", "high"))
        self.assertIn("risk from diff, not in plan", fields["reason"])
        self.assertIn("src/secrets/key.py", fields["reason"])

    def test_a_review_of_a_risky_change_steps_above_the_implemented_tier(self):
        self.risky(max_tier="frontier")
        self.scenario(issue=IDP_ISSUE)
        fields = self.routed("--unit", "review", "--issue", "717", "--implemented-tier",
                             "default")
        self.assertEqual(fields["tier"], "frontier")
        self.assertNotIn("extra_review", fields)

    def test_a_risky_review_blocked_by_the_cap_asks_for_an_extra_review(self):
        self.risky()
        self.scenario(issue=IDP_ISSUE)
        fields = self.routed("--unit", "review", "--issue", "717", "--implemented-tier",
                             "default")
        self.assertEqual((fields["tier"], fields["effort"], fields["extra_review"]),
                         ("default", "high", "yes"))

    def test_a_risky_review_without_the_implemented_tier_assumes_max_tier(self):
        self.risky()
        self.scenario(issue=IDP_ISSUE)
        fields = self.routed("--unit", "review", "--issue", "717")
        self.assertEqual((fields["tier"], fields["effort"], fields["extra_review"]),
                         ("default", "high", "yes"))
        self.assertIn("no --implemented-tier: it counts as max_tier", fields["reason"])

    def test_the_risk_review_step_comes_from_the_config(self):
        self.risky(max_tier="frontier", risk_review_step=2)
        self.scenario(issue=IDP_ISSUE)
        fields = self.routed("--unit", "review", "--issue", "717", "--implemented-tier",
                             "balanced")
        self.assertEqual(fields["tier"], "frontier")
        self.assertIn("2 above the implemented tier balanced", fields["reason"])
        self.assertNotIn("extra_review", fields)

    def test_an_invalid_risk_review_step_counts_as_one_and_blocks_step_downs(self):
        self.risky(max_tier="frontier", risk_review_step=-1)
        self.scenario(issue=IDP_ISSUE)
        fields = self.routed("--unit", "review", "--issue", "717", "--implemented-tier",
                             "balanced")
        self.assertEqual(fields["tier"], "default")
        self.assertIn("risk_review_step -1 is not a whole number", fields["reason"])
        self.assertIn("1 above the implemented tier balanced", fields["reason"])

    # --- --pr: the issue that holds the plan ---------------------------------------------------

    UPSTREAM = "## Scope\nThe upstream report, with no plan note.\n"

    def test_a_pr_reads_the_plan_from_the_issue_reference_line(self):
        # The Goal names the upstream issue before the ticket's Issue Reference line; only
        # the ticket carries the Risk line, so the floor must come from it.
        self.risky()
        self.unit("review", tier="balanced")
        body = ("## Goal\nRoute risk up (Resolves #1111, router part).\n\n"
                "- **Issue Reference**: Closes #717\n")
        self.scenario(pr=dict(self.pr(), body=body), issues={
            "1111": self.UPSTREAM, "717": SMALL_ISSUE + "- **Risk**: authn\n"})
        fields = self.routed("--unit", "review", "--pr", "9", "--implemented-tier", "fast")
        self.assertEqual((fields["tier"], fields["effort"]), ("default", "high"))
        self.assertIn("risk floor (authn)", fields["reason"])
        self.assertNotIn("no Owns line", fields["reason"])
        self.assertIn(["issue", "view", "717", "--json", "body"], self.gh_calls())
        self.assertNotIn(["issue", "view", "1111", "--json", "body"], self.gh_calls())

    def test_several_closing_references_without_an_issue_reference_are_no_plan(self):
        self.enable()
        body = "Resolves #1111.\n\nCloses #717\n"
        self.scenario(pr=dict(self.pr(), body=body),
                      issues={"1111": SMALL_ISSUE, "717": SMALL_ISSUE})
        fields = self.routed("--unit", "review", "--pr", "9", "--implemented-tier", "fast")
        self.assertEqual(fields["tier"], "default")
        self.assertIn("no step-down", fields["reason"])
        self.assertIn("several issues (#1111, #717) and no Issue Reference line",
                      fields["reason"])

    def test_a_sole_closing_reference_still_names_the_plan(self):
        self.enable()
        body = "Fixes #717.\n\nCloses #717 again, the same issue.\n"
        self.scenario(pr=dict(self.pr(), body=body), issues={"717": SMALL_ISSUE})
        fields = self.routed("--unit", "review", "--pr", "9", "--implemented-tier", "fast")
        self.assertEqual(fields["tier"], "balanced")
        self.assertIn("one tier down", fields["reason"])

    def test_pr_features_keeps_the_pr_number_apart_from_the_plan_issue(self):
        # #1289: pr_features rebound its `number` parameter, the PR, to the plan issue.
        pr = dict(self.pr(), body="- **Issue Reference**: Closes #717\n")
        answers = {("pr", "view", "9"): pr, ("issue", "view", "717"): {"body": SMALL_ISSUE}}
        with mock.patch.object(model_route, "gh_json", lambda *args: answers[args[:3]]):
            features = model_route.pr_features("9", {})
        self.assertEqual((features["pr"], features["issue"]), (9, 717))

    def test_a_cross_repo_issue_reference_is_not_read_as_a_local_issue(self):
        # #1289: `Closes other/repo#5` read local issue #5 as the plan.
        self.enable()
        body = "- **Issue Reference**: Closes other/repo#5\n"
        self.scenario(pr=dict(self.pr(), body=body), issues={"5": SMALL_ISSUE})
        fields = self.routed("--unit", "review", "--pr", "9", "--implemented-tier", "fast")
        self.assertEqual(fields["tier"], "default")
        self.assertIn("no step-down", fields["reason"])
        self.assertNotIn(["issue", "view", "5", "--json", "body"], self.gh_calls())

    def test_a_local_reference_after_a_cross_repo_one_names_the_plan(self):
        self.enable()
        body = "- **Issue Reference**: Part of other/repo#5; Closes #717\n"
        self.scenario(pr=dict(self.pr(), body=body), issues={"5": FEATURELESS_ISSUE,
                                                             "717": SMALL_ISSUE})
        fields = self.routed("--unit", "review", "--pr", "9", "--implemented-tier", "fast")
        self.assertEqual(fields["tier"], "balanced")
        self.assertIn(["issue", "view", "717", "--json", "body"], self.gh_calls())
        self.assertNotIn(["issue", "view", "5", "--json", "body"], self.gh_calls())

    # --- fail-safe: no step-down without the plan or the tier -------------------------------

    def test_a_review_without_the_implemented_tier_does_not_step_down(self):
        self.enable()
        self.scenario(issue=SMALL_ISSUE)
        fields = self.routed("--unit", "review", "--issue", "717")
        self.assertEqual(fields["tier"], "default")
        self.assertIn("no --implemented-tier", fields["reason"])
        self.assertEqual(self.routed("--unit", "review", "--issue", "717",
                                     "--implemented-tier", "fast")["tier"], "balanced")

    def test_an_issue_without_an_owns_line_does_not_step_down(self):
        self.enable()
        self.scenario(issue=FEATURELESS_ISSUE, pr=self.pr())
        self.assertEqual(self.routed("--unit", "implement", "--issue", "717")["tier"], "default")
        fields = self.routed("--unit", "review", "--pr", "9", "--implemented-tier", "fast")
        self.assertEqual(fields["tier"], "default")
        self.assertIn("no Owns line", fields["reason"])

    def test_a_pr_with_a_planned_issue_still_steps_down(self):
        self.enable()
        self.scenario(issue=SMALL_ISSUE, pr=dict(self.pr(), body="Closes #717"))
        fields = self.routed("--unit", "review", "--pr", "9", "--implemented-tier", "fast")
        self.assertEqual(fields["tier"], "balanced")

    def test_an_owned_directory_does_not_step_down(self):
        self.enable()
        self.scenario(issue="## Plan note\n- **Owns**: `scripts/`.\n")
        fields = self.routed("--unit", "implement", "--issue", "717")
        self.assertEqual(fields["tier"], "default")
        self.assertIn("directory or glob", fields["reason"])

    def test_an_unreadable_risk_config_does_not_step_down(self):
        self.enable(risk_paths="config/idp/**")
        self.scenario(issue=SMALL_ISSUE)
        fields = self.routed("--unit", "implement", "--issue", "717")
        self.assertEqual(fields["tier"], "default")
        self.assertIn("risk_paths", fields["reason"])

    # --- --check-config ----------------------------------------------------------------------

    def tracked(self, *paths):
        env = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1",
                   **QUIET_GIT)
        subprocess.run(["git", "init", "-q", str(self.tmp)], env=env, check=True)
        for path in paths:
            (self.tmp / path).parent.mkdir(parents=True, exist_ok=True)
            (self.tmp / path).write_text("x\n")
            subprocess.run(["git", "add", path], cwd=self.tmp, env=env, check=True)

    def test_check_config_names_a_risk_glob_that_matches_no_tracked_file(self):
        self.tracked("config/idp/a.yaml", "src/secrets/key.py")
        self.risky()
        result = self.route("--check-config")
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        config = json.loads(self.config_path.read_text())
        config["model_routing"]["risk_paths"].append({"glob": "src/gone/**", "domain": "authn"})
        self.config(config)
        result = self.route("--check-config")
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("src/gone/**", result.stderr)
        self.assertNotIn("config/idp/**", result.stderr)

    def test_check_config_refuses_an_unconfigured_risk_floor(self):
        self.tracked("config/idp/a.yaml", "src/secrets/key.py")
        self.risky(risk_floor="turbo")
        result = self.route("--check-config")
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("risk_floor", result.stderr)

    def test_the_template_config_passes_check_config(self):
        result = run_script(SCRIPT, ["--check-config"], env=self.env, cwd=REPO_ROOT)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)


RECORDS_SCRIPT = REPO_ROOT / "scripts" / "agent_records.py"
TICKET_LINE = "**Ticket branch**: `feat/ticket-74.3-risk-floor`\n"


class RouteRecordTest(RouterCase):
    """One route record per routing call (#1140), read by scripts/agent_records.py."""

    def setUp(self):
        super().setUp()
        self.enable(risk_paths=json.loads(json.dumps(RISK_PATHS)), risk_floor="default")

    def written(self):
        if not self.records.exists():
            return []
        return [json.loads(line) for line in self.records.read_text().splitlines()]

    def test_one_route_appends_exactly_one_record_with_the_keys(self):
        self.scenario(issue=TICKET_LINE + IDP_ISSUE)
        fields = self.routed("--unit", "implement", "--issue", "717")
        records = self.written()
        self.assertEqual(len(records), 1, records)
        record = records[0]
        for key in ("record", "v", "time", "branch", "unit", "tier", "effort", "risk",
                    "risk_domains", "issue", "pr", "head", "sprint", "extra_review", "reason"):
            self.assertIn(key, record)
        self.assertEqual(record["record"], "route")
        self.assertEqual((record["unit"], record["tier"], record["effort"]),
                         ("implement", fields["tier"], fields["effort"]))
        self.assertEqual((record["risk"], record["risk_domains"]), ("path", ["idp-config"]))
        # The sprint key is text since #1713, so a lettered sprint has one.
        self.assertEqual((record["issue"], record["pr"], record["sprint"]), (717, None, "74"))
        self.assertFalse(record["extra_review"])
        self.assertEqual(record["reason"], fields["reason"])

    def test_each_call_appends_one_more_record(self):
        self.scenario(issue=IDP_ISSUE)
        self.routed("--unit", "implement", "--issue", "717")
        self.routed("--unit", "research", "--issue", "717")
        self.assertEqual([r["unit"] for r in self.written()], ["implement", "research"])

    def test_the_risk_class_names_where_the_risk_came_from(self):
        cases = (
            ("none", SMALL_ISSUE, ("--unit", "implement", "--issue", "717")),
            ("line", SMALL_ISSUE + "- **Risk**: authn\n",
             ("--unit", "implement", "--issue", "717")),
            ("diff", SMALL_ISSUE, ("--unit", "review", "--implemented-tier", "default",
                                   "--pr", "9")),
        )
        for risk, issue, args in cases:
            with self.subTest(risk=risk):
                if self.records.exists():
                    self.records.unlink()
                self.scenario(issue=issue, pr=dict(
                    self.pr(files=(("scripts/thing.py", 8, 2), ("config/idp/a.yaml", 1, 0))),
                    body="**Issue Reference**: Closes #717"))
                self.routed(*args)
                self.assertEqual(self.written()[-1]["risk"], risk)

    def test_a_pr_route_names_its_pr_plan_issue_head_and_sprint(self):
        self.scenario(issue=IDP_ISSUE, pr=dict(self.pr(head="b" * 40),
                                               body="**Issue Reference**: Closes #717"))
        fields = self.routed("--unit", "review", "--implemented-tier", "default", "--pr", "9")
        record = self.written()[-1]
        self.assertEqual((record["pr"], record["issue"], record["head"], record["sprint"]),
                         (9, 717, "b" * 40, "1"))
        self.assertEqual(fields["extra_review"], "yes")
        self.assertTrue(record["extra_review"])

    def test_a_route_on_a_lettered_sprint_is_reported_under_that_sprint_only(self):
        # #1713 (ticket 103.1 AC1): the PR's base, then the issue's ticket branch, name
        # sprint 15d; the report lists both routes under 15d and none under 15.
        self.scenario(issue="**Ticket branch**: `perf/ticket-15d.1-speed`\n" + IDP_ISSUE,
                      pr=dict(self.pr(head="d" * 40), baseRefName="feat/sprint-15d-records",
                              body="**Issue Reference**: Closes #717"))
        self.routed("--unit", "implement", "--issue", "717")
        self.routed("--unit", "review", "--implemented-tier", "default", "--pr", "9")
        self.assertEqual([record["sprint"] for record in self.written()], ["15d", "15d"])

        def routes(sprint):
            result = run_script(RECORDS_SCRIPT, ["--file", str(self.records), "--sprint",
                                                 sprint, "--format", "json"], cwd=self.tmp)
            self.assertEqual(result.returncode, 0, result.stderr)
            report = json.loads(result.stdout)
            return sum(row["routes"] for row in report["route_escapes"])

        self.assertEqual((routes("15d"), routes("15")), (2, 0))

    def test_agent_records_false_writes_no_route_record(self):
        config = json.loads(self.config_path.read_text())
        config["agent_records"] = False
        self.config(config)
        self.scenario(issue=IDP_ISSUE)
        self.routed("--unit", "implement", "--issue", "717")
        self.assertEqual(self.written(), [])

    def test_the_record_adds_no_output_to_the_route(self):
        self.scenario(issue=IDP_ISSUE)
        recorded = self.route("--unit", "implement", "--issue", "717")
        config = json.loads(self.config_path.read_text())
        config["agent_records"] = False
        self.config(config)
        unrecorded = self.route("--unit", "implement", "--issue", "717")
        self.assertEqual(len(self.written()), 1)
        self.assertEqual((recorded.returncode, recorded.stdout, recorded.stderr),
                         (0, unrecorded.stdout, ""))

    def test_a_record_that_cannot_be_written_never_fails_the_route(self):
        self.env["AGENT_RECORDS_FILE"] = str(self.tmp / "missing" / "dir" / "records.jsonl")
        self.scenario(issue=IDP_ISSUE)
        result = self.route("--unit", "implement", "--issue", "717")
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        self.assertIn("tier: default", result.stdout)
        self.assertFalse((self.tmp / "missing").exists())

    def test_a_disabled_router_still_records_its_route(self):
        config = json.loads(self.config_path.read_text())
        config["model_routing"]["enabled"] = False
        self.config(config)
        self.routed("--unit", "implement", "--issue", "717")
        record = self.written()[-1]
        self.assertEqual((record["tier"], record["risk"], record["issue"]),
                         ("default", "none", 717))

    def test_agent_records_reports_the_escape_table_for_a_routed_sprint(self):
        # Sprint 74.3's records: an implement route, then a review of its PR, whose head
        # a later CHANGES verdict names. The implement route escaped; the review raised it.
        self.scenario(issue=TICKET_LINE + IDP_ISSUE,
                      pr=dict(self.pr(head="c" * 40), baseRefName="feat/sprint-74-risk",
                              body="**Issue Reference**: Closes #717"))
        self.routed("--unit", "implement", "--issue", "717")
        self.routed("--unit", "review", "--implemented-tier", "default", "--pr", "9")
        verdicts = self.tmp / "verdicts.jsonl"
        verdicts.write_text(json.dumps({"verdict": "CHANGES", "head": "c" * 12,
                                        "agent_type": "reviewer", "agent_id": "r1",
                                        "time": "2999-01-01T00:00:00+00:00"}) + "\n")
        result = run_script(RECORDS_SCRIPT, ["--file", str(self.records), "--verdicts",
                                             str(verdicts), "--sprint", "74"], cwd=self.tmp)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Route escapes by tier and risk class", result.stdout)
        self.assertIn("default / path: 2 route(s), 2 followed to a PR, 1 escaped (50%), "
                      "1 later CHANGES", result.stdout)


MODELS = {"claude": {"fast": "claude-small", "balanced": "claude-medium",
                     "default": "claude-large"},
          "grok": {"fast": "grok-small", "balanced": "grok-medium", "default": "grok-large"}}


class RuntimeMapTest(RouterCase):
    """`--runtime` prints the model `model_routing.models.<runtime>.<tier>` names (#1175)."""

    def mapped(self, models=MODELS, **fields):
        self.enable(models=json.loads(json.dumps(models)), **fields)
        self.scenario(issue=FEATURELESS_ISSUE)

    def test_a_mapped_tier_prints_its_model_after_the_tier(self):
        self.mapped()
        for runtime, model in (("claude", "claude-medium"), ("grok", "grok-medium")):
            with self.subTest(runtime=runtime):
                result = self.route("--unit", "research", "--issue", "717", "--runtime", runtime)
                self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
                self.assertEqual(result.stdout.splitlines(), [
                    "tier: balanced", f"model: {model}", "effort: medium",
                    "reason: research unit tier balanced"])

    def test_a_tier_without_a_model_is_named_as_unmapped_for_the_runtime(self):
        self.mapped(max_tier="frontier")
        self.unit("implement", tier="frontier")
        fields = self.routed("--unit", "implement", "--issue", "717", "--runtime", "claude")
        self.assertEqual(fields["tier"], "frontier")
        self.assertTrue(fields["model"].startswith("unmapped"), fields["model"])
        self.assertIn("model_routing.models.claude.frontier", fields["model"])

    def test_a_runtime_without_an_entry_is_unmapped_and_still_routes(self):
        # The launcher's name `agy` reads the entry of the records' name `antigravity`.
        self.mapped()
        for runtime, key in (("antigravity", "antigravity"), ("agy", "antigravity"),
                             ("neo", "neo")):
            with self.subTest(runtime=runtime):
                fields = self.routed("--unit", "implement", "--issue", "717", "--runtime",
                                     runtime)
                self.assertEqual(fields["tier"], "default")
                self.assertTrue(fields["model"].startswith("unmapped"), fields["model"])
                self.assertIn(f"model_routing.models.{key}.default", fields["model"])

    def test_the_launchers_runtime_name_reads_the_antigravity_entry(self):
        self.mapped(models={"antigravity": {"default": "agy-large"}})
        for runtime in ("antigravity", "agy"):
            with self.subTest(runtime=runtime):
                fields = self.routed("--unit", "implement", "--issue", "717", "--runtime",
                                     runtime)
                self.assertEqual(fields["model"], "agy-large")

    def test_a_missing_or_malformed_map_is_no_runtime_mapped(self):
        # An installed project's config has no `models` key: never an error.
        self.enable()
        self.scenario(issue=FEATURELESS_ISSUE)
        for models in ("absent", None, ["claude"], "claude", {"claude": "claude-large"},
                       {"claude": ["claude-large"]}, {"claude": {"default": 7}},
                       {"claude": {"default": ""}}, {"claude": {"default": "  "}}):
            with self.subTest(models=models):
                config = json.loads(self.config_path.read_text())
                config["model_routing"].pop("models", None)
                if models != "absent":
                    config["model_routing"]["models"] = models
                self.config(config)
                result = self.route("--unit", "implement", "--issue", "717", "--runtime",
                                    "claude")
                self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
                self.assertEqual(result.stderr, "")
                lines = result.stdout.splitlines()
                self.assertEqual(lines[0], "tier: default")
                self.assertTrue(lines[1].startswith("model: unmapped"), lines[1])

    def test_the_map_is_read_with_routing_off_and_without_the_key(self):
        self.config({"model_routing": {"enabled": False, "models": MODELS}})
        fields = self.routed("--unit", "review", "--pr", "9", "--runtime", "claude")
        self.assertEqual((fields["tier"], fields["model"]), ("default", "claude-large"))
        self.assertIn("disabled", fields["reason"])
        self.assertEqual(self.gh_calls(), [])
        for config in ({}, {"model_routing": "on"}):
            with self.subTest(config=config):
                self.config(config)
                fields = self.routed("--unit", "review", "--pr", "9", "--runtime", "claude")
                self.assertEqual(fields["tier"], "default")
                self.assertTrue(fields["model"].startswith("unmapped"), fields["model"])

    def test_an_unknown_runtime_is_a_usage_error_that_names_the_runtimes(self):
        self.mapped()
        result = self.route("--unit", "implement", "--issue", "717", "--runtime", "vscode")
        self.assertEqual(result.returncode, 2, result.stdout)
        self.assertEqual(result.stdout, "")
        self.assertIn("vscode", result.stderr)
        for runtime in ("claude", "antigravity", "grok", "neo", "agy"):
            self.assertIn(runtime, result.stderr)

    def test_the_cursor_runtime_is_a_usage_error(self):
        # #1390: Cursor support is removed; Grok Build reads the `grok` entry.
        self.assertNotIn("cursor", model_route.RUNTIMES)
        self.mapped()
        result = self.route("--unit", "implement", "--issue", "717", "--runtime", "cursor")
        self.assertEqual(result.returncode, 2, result.stdout)
        self.assertEqual(result.stdout, "")
        self.assertIn("invalid choice: 'cursor'", result.stderr)

    def test_without_runtime_the_output_is_as_on_the_sprint_base(self):
        # Pinned byte for byte: a caller that parses the router's lines sees no `model:` line.
        expected = "tier: default\neffort: default\nreason: model_routing is absent: " \
                   "the default tier\n"
        self.assertEqual(self.route("--unit", "implement", "--issue", "717").stdout, expected)
        self.config({"model_routing": {"enabled": False, "models": MODELS}})
        expected = "tier: default\neffort: default\nreason: model_routing is disabled: " \
                   "the default tier\n"
        self.assertEqual(self.route("--unit", "implement", "--issue", "717").stdout, expected)
        self.mapped()
        self.assertEqual(self.route("--unit", "research", "--issue", "717").stdout,
                         "tier: balanced\neffort: medium\nreason: research unit tier balanced\n")
        self.scenario(pr=self.pr())
        self.assertEqual(
            self.route("--unit", "rebase", "--pr", "9").stdout,
            "tier: fast\neffort: low\nturns: 30\nreason: rebase unit tier fast; fully checked "
            "by a script: low effort and turn budget from the table\n")

    def test_the_route_record_is_the_same_with_and_without_runtime(self):
        self.mapped()
        self.routed("--unit", "research", "--issue", "717")
        self.routed("--unit", "research", "--issue", "717", "--runtime", "claude")
        first, second = (json.loads(line) for line in self.records.read_text().splitlines())
        first.pop("time")
        second.pop("time")
        self.assertEqual(first, second)

    # --- the template's map (AC4) ------------------------------------------------------------

    @unittest.skipUnless(TEMPLATE, PROJECT_CONFIG)
    def test_the_template_config_maps_claude_code_and_grok_and_nothing_else(self):
        # #1389 AC5: `grok models` lists one model on the template's account, `grok-4.7`
        # (live capture of 2026-12-13, grok 2.0.15); the `cursor` map is gone.
        config = json.loads((REPO_ROOT / ".agents" / "config.json").read_text(encoding="utf-8"))
        routing = config["model_routing"]
        self.assertIs(routing["enabled"], False)
        self.assertEqual(routing["models"], {
            "claude": {"fast": "haiku", "balanced": "sonnet", "default": "opus"},
            "grok": {"fast": "grok-4.7", "balanced": "grok-4.7", "default": "grok-4.7"}})
        # What the router prints from it: no model for `frontier`, or for a runtime
        # without an entry.
        self.assertEqual(model_route.model_line(config, "claude", "balanced"), "model: sonnet")
        for tier in ("fast", "balanced", "default"):
            self.assertEqual(model_route.model_line(config, "grok", tier), "model: grok-4.7")
        for runtime in ("claude", "grok"):
            self.assertTrue(model_route.model_line(config, runtime, "frontier")
                            .startswith("model: unmapped"))
        for runtime in ("antigravity", "agy", "neo"):
            for tier in model_route.ORDER:
                with self.subTest(runtime=runtime, tier=tier):
                    self.assertTrue(model_route.model_line(config, runtime, tier)
                                    .startswith("model: unmapped"))

    @unittest.skipUnless(TEMPLATE, PROJECT_CONFIG)
    def test_the_template_routes_grok_to_a_model_and_an_effort_the_cli_accepts(self):
        # #1389 AC5: every unit, with the template's own map and units, prints `grok-4.7` and
        # an effort the launcher sends as `--reasoning-effort` (a canonical level,
        # G/14-headless-mode.md:63) or `default`, which sends no flag. grok 2.0.15 accepts a
        # level for `grok-4.7`, which has none: exit 0 and the warning "Grok 4.7 has no effort
        # levels; ignoring --effort/--reasoning-effort high" (the Lead's live run, 2026-12-14).
        template = json.loads((REPO_ROOT / ".agents" / "config.json").read_text(
            encoding="utf-8"))
        routing = {**template["model_routing"], "enabled": True}
        self.config({"model_routing": routing})
        self.scenario(issue=FEATURELESS_ISSUE)
        accepted = ("default", "none", "minimal", "low", "medium", "high", "xhigh", "max")
        for unit in model_route.UNITS:
            with self.subTest(unit=unit):
                fields = self.routed("--unit", unit, "--issue", "717", "--runtime", "grok")
                self.assertEqual(fields["model"], "grok-4.7")
                self.assertIn(fields["effort"], accepted)

    # --- --check-config ----------------------------------------------------------------------

    def test_check_config_names_each_fault_of_the_models_block(self):
        for models, named in ((["claude"], "models"),
                              ({"vscode": {"default": "x"}}, "vscode"),
                              ({"agy": {"default": "x"}}, "agy"),
                              ({"claude": "claude-large"}, "models.claude"),
                              ({"claude": {"turbo": "x"}}, "models.claude.turbo"),
                              ({"claude": {"default": 7}}, "models.claude.default"),
                              ({"grok": {"fast": ""}}, "models.grok.fast"),
                              # #1390: a project's leftover cursor entry is a fault.
                              ({"cursor": {"fast": "x"}}, "unknown runtime 'cursor'")):
            with self.subTest(models=models):
                self.enable(models=models)
                result = self.route("--check-config")
                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn(named, result.stderr)

    def test_check_config_passes_a_well_formed_or_missing_models_block(self):
        for models in ("absent", {}, MODELS, {"antigravity": {"frontier": "agy-large"}}):
            with self.subTest(models=models):
                self.enable(**({} if models == "absent" else {"models": models}))
                result = self.route("--check-config")
                self.assertEqual(result.returncode, 0, result.stderr + result.stdout)

    def test_check_config_warns_when_routing_is_on_and_maps_no_runtime(self):
        # A project that turned routing on before #1175 and updated has no `models` block:
        # every unit then runs on the session's model, so the check names it (a warning, not
        # a fault: the exit status stays 0 and `--check-config` of a project still passes).
        for models in ("absent", {}):
            with self.subTest(models=models):
                self.enable(**({} if models == "absent" else {"models": models}))
                result = self.route("--check-config")
                self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
                self.assertIn("warning", result.stderr)
                self.assertIn("model_routing.models", result.stderr)
        for fields in ({"models": MODELS}, {"enabled": False}):
            with self.subTest(fields=fields):
                self.enable(**fields)
                result = self.route("--check-config")
                self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
                self.assertNotIn("warning", result.stderr)


class RereviewTest(unittest.TestCase):
    """`rereview` asks review_delta.py about a real repository; only `gh` is faked."""

    def setUp(self):
        self.use(copy_of_fixture(self, self.build))
        self.git("remote", "set-url", "origin", str(self.remote))
        self.reviewed = self.git("rev-parse", TICKET)
        config = {"max_review_iterations": 3, "protected_paths": [".agents/"],
                  "model_routing": routing()}
        self.config_path.write_text(json.dumps(config))

    def use(self, tmp):
        self.tmp = tmp
        self.env = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1",
                        GIT_AUTHOR_NAME="Test", GIT_AUTHOR_EMAIL="test@example.com",
                        GIT_COMMITTER_NAME="Test", GIT_COMMITTER_EMAIL="test@example.com",
                        FAKE_GH_LOG=str(tmp / "gh.log"),
                        FAKE_GH_SCENARIO=str(tmp / "scenario.json"),
                        AGENT_RECORDS_FILE=str(tmp / "records.jsonl"), **QUIET_GIT)
        self.env["PATH"] = f"{tmp / 'bin'}{os.pathsep}{self.env['PATH']}"
        self.remote = tmp / "remote.git"
        self.repo = tmp / "repo"
        self.config_path = tmp / "config.json"

    def build(self, tmp):
        self.use(tmp)
        (tmp / "bin").mkdir()
        write_python_fake(tmp / "bin" / "gh", FAKE_GH)
        bare_push_target(self.remote, env=self.env, branch="main")
        self.git("clone", str(self.remote), str(self.repo), cwd=tmp)
        self.commit("README.md", "Readme\n")
        self.git("switch", "-c", SPRINT)
        self.git("push", "-u", "origin", SPRINT)
        self.git("switch", "-c", TICKET)
        self.commit("thing.py", "".join(f"line {n}\n" for n in range(40)))
        self.git("push", "-u", "origin", TICKET)

    def git(self, *args, cwd=None):
        result = subprocess.run(["git", *args], cwd=cwd or self.repo, env=self.env,
                                capture_output=True, text=True, check=False)
        if result.returncode != 0:
            self.fail(f"git {' '.join(args)} failed: {result.stderr}")
        return result.stdout.strip()

    def commit(self, name, text):
        (self.repo / name).write_text(text)
        self.git("add", name)
        self.git("commit", "-m", f"change {name}")
        return self.git("rev-parse", "HEAD")

    def scenario(self, head, comments, checks=(PASSED,)):
        pr = {"baseRefName": SPRINT, "headRefOid": head,
              "files": [{"path": "thing.py", "additions": 40, "deletions": 0}],
              "comments": comments, "reviews": [], "statusCheckRollup": list(checks)}
        (self.tmp / "scenario.json").write_text(json.dumps({"issue": None, "pr": pr}))

    def routed(self, *extra):
        result = run_script(SCRIPT, ["--unit", "rereview", "--pr", "9", "--config",
                                     str(self.config_path), *extra], env=self.env,
                            cwd=self.repo)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        return dict(line.partition(": ")[::2] for line in result.stdout.splitlines())

    def rereview_unit(self, tier):
        config = json.loads(self.config_path.read_text())
        config["model_routing"]["units"]["rereview"]["tier"] = tier
        self.config_path.write_text(json.dumps(config))

    def test_an_identical_patch_with_green_checks_routes_to_fast(self):
        # Kept by #1175: the patch is the one already reviewed, and a script checks the rest.
        self.scenario(self.reviewed, [verdict("APPROVE", self.reviewed, "Findings: none.")])
        fields = self.routed()
        self.assertEqual((fields["tier"], fields["effort"]), ("fast", "low"))
        self.assertIn("identical", fields["reason"])
        self.assertNotIn("implement-tier guardrail", fields["reason"])

    def test_an_identical_patch_with_a_failed_check_is_not_fast(self):
        self.scenario(self.reviewed, [verdict("APPROVE", self.reviewed, "Findings: none.")],
                      checks=(FAILED,))
        self.assertEqual(self.routed()["tier"], "default")

    def test_a_delta_keeps_the_rereview_tier(self):
        head = self.commit("thing.py", "".join(f"line {n}\n" for n in range(41)))
        self.git("push", "origin", TICKET)
        self.scenario(head, [verdict("APPROVE", self.reviewed, "Findings: none.")])
        fields = self.routed()
        self.assertEqual(fields["tier"], "default")
        self.assertIn("delta", fields["reason"])
        self.assertNotIn("implement-tier guardrail", fields["reason"])

    def test_a_rereview_unit_below_the_implement_tier_is_raised_to_it(self):
        # #1175: a project's own table (an installed config keeps `rereview: balanced`) never
        # routes the rereview of a changed patch below the ticket's implement tier.
        self.rereview_unit("balanced")
        head = self.commit("thing.py", "".join(f"line {n}\n" for n in range(41)))
        self.git("push", "origin", TICKET)
        self.scenario(head, [verdict("APPROVE", self.reviewed, "Findings: none.")])
        fields = self.routed()
        self.assertEqual(fields["tier"], "default")
        self.assertIn("implement-tier guardrail", fields["reason"])
        # The tier the Lead names as the implementer's is the floor instead.
        fields = self.routed("--implemented-tier", "balanced")
        self.assertEqual(fields["tier"], "balanced")
        self.assertNotIn("implement-tier guardrail", fields["reason"])

    def test_an_identical_patch_that_is_not_fast_is_never_below_the_implement_tier(self):
        self.rereview_unit("balanced")
        self.scenario(self.reviewed, [verdict("APPROVE", self.reviewed, "Findings: none.")],
                      checks=(FAILED,))
        fields = self.routed()
        self.assertEqual(fields["tier"], "default")
        self.assertIn("implement-tier guardrail", fields["reason"])

    def test_a_delta_after_a_substantive_changes_stays_escalated(self):
        head = self.commit("thing.py", "".join(f"line {n}\n" for n in range(41)))
        self.git("push", "origin", TICKET)
        self.scenario(head, [verdict("CHANGES", self.reviewed)])
        fields = self.routed()
        self.assertEqual(fields["tier"], "default")
        self.assertIn("escalated", fields["reason"])

    def test_an_identical_patch_after_a_substantive_changes_is_not_fast(self):
        self.scenario(self.reviewed, [verdict("CHANGES", self.reviewed)])
        fields = self.routed()
        self.assertEqual(fields["tier"], "default")
        self.assertIn("escalated", fields["reason"])

    def test_a_rewrite_routes_as_a_full_review(self):
        head = self.commit("thing.py", "".join(f"other {n}\n" for n in range(60)))
        self.git("push", "origin", TICKET)
        self.scenario(head, [verdict("APPROVE", self.reviewed, "Findings: none.")])
        fields = self.routed()
        self.assertEqual((fields["tier"], fields["effort"]), ("default", "high"))
        self.assertIn("rewrite", fields["reason"])


if __name__ == "__main__":
    unittest.main()
