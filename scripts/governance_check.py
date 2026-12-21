#!/usr/bin/env python3
"""Check that the repository's GitHub rules match the delivery mode (template ADR 0008).

Read-only. For the configured `delivery_mode`, it reads the rules that apply to `main`, `dev`,
a sprint branch, and a prototype branch, and the repository's merge methods, and reports each
difference from the rulesets in `.agents/rulesets/`:

  main, dev        pull request, required checks, no deletion or force push, and restricted
                   updates, so only a bypass actor (the maintainer) merges
  feat/sprint-*    pull request, required checks, no force push; restricted updates in
                   supervised mode only (otherwise agents could not merge tickets)
  proto/*          pull request, required checks, no force push, no restricted updates
                   (prototype mode only)
  signatures       required on all of them when require_signed_commits is true
  merge methods    merge commits only

A hotfix branch (`hotfix/X.Y.Z-<slug>`, template ADR 0043) and its back-merge branch carry no
ruleset of their own, so no rule is expected on them: their PRs go into `main` and `dev`, whose
rules above apply, and PR Hygiene (`scripts/pr_checks.py`) checks each one's base and the
hotfix's patch version.

The per-mode rules live in `scripts/lib/branches.py`, which `scripts/agent_merge.py` checks the
base of a PR against before it merges. With --agent, run as the agent identity: it also fails
if that identity can bypass a ruleset that restricts updates.

With rulesets set to unavailable in the config (a plan without rulesets, such as a private
repository on GitHub Free, #226), it reads no branch rules and runs no bypass probe: it reports
that gap as KNOWN GAP and checks only the merge methods.

Usage: scripts/governance_check.py [--agent] [--config PATH]
Exit status: 0 no drift, 1 drift found, 2 usage or configuration error.
"""
import argparse
import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lib.branches import (  # noqa: E402
    RESTRICTED_UPDATES, SETUP_STEP, expected_rules, rule_problems, rulesets_available)

DEFAULT_CONFIG = Path(__file__).resolve().parent.parent / ".agents" / "config.json"
MODES = ("supervised", "delegated", "prototype")
SPRINT = "feat/sprint-0-governance-check"
PROTO = "proto/governance-check"
KNOWN_GAP = ("this plan has no rulesets (maintainer-acknowledged): nothing on GitHub restricts "
             "updates to main, dev, or sprint branches; branch rules and the --agent bypass "
             "probe are not checked")


class CheckError(Exception):
    """GitHub could not be read."""


def gh_api(path):
    result = subprocess.run(["gh", "api", f"repos/{{owner}}/{{repo}}{path}"],
                            capture_output=True, text=True, check=False)
    if result.returncode != 0:
        raise CheckError(f"`gh api {path or '/'}` failed: {result.stderr.strip()}")
    return json.loads(result.stdout)


def expectations(mode, signed):
    """Maps each probed branch to (required rule types, forbidden rule types)."""
    probes = {branch: expected_rules(mode, signed, branch)
              for branch in ("main", "dev", SPRINT, PROTO)}
    return {branch: expected for branch, expected in probes.items() if expected is not None}


def check_branch(mode, branch, required, forbidden, agent):
    found = gh_api(f"/rules/branches/{branch}")
    problems = rule_problems(mode, branch, found, required, forbidden)
    if agent:
        for ruleset_id in sorted({r["ruleset_id"] for r in found
                                  if r["type"] == RESTRICTED_UPDATES}):
            bypass = gh_api(f"/rulesets/{ruleset_id}")["current_user_can_bypass"]
            if bypass != "never":
                problems.append(f"this identity can bypass ruleset {ruleset_id} ({bypass})")
    return problems


def check_repository():
    repo = gh_api("")
    problems = [f"{method} merging is enabled"
                for method, key in (("squash", "allow_squash_merge"), ("rebase", "allow_rebase_merge"))
                if repo.get(key)]
    if not repo.get("allow_merge_commit"):
        problems.append("merge commits are disabled")
    return problems


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--agent", action="store_true",
                        help="also fail if the current identity can bypass restricted updates")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    args = parser.parse_args(argv)
    config = json.loads(args.config.read_text(encoding="utf-8"))
    mode = config.get("delivery_mode", "supervised")
    if mode not in MODES:
        parser.error(f"unknown delivery_mode {mode!r} in {args.config}")
    try:
        available = rulesets_available(config)
    except ValueError as error:
        parser.error(str(error))

    print(f"Delivery mode: {mode}")
    if not available:
        print(f"KNOWN GAP rules: {KNOWN_GAP}")
    drift = False
    try:
        results = [(branch, check_branch(mode, branch, required, forbidden, args.agent))
                   for branch, (required, forbidden)
                   in expectations(mode, config.get("require_signed_commits") is True).items()
                   if available]
        results.append(("repository", check_repository()))
    except CheckError as error:
        print(f"Error: {error}", file=sys.stderr)
        return 2
    for name, problems in results:
        if problems:
            drift = True
            print(f"FAIL  {name}: {'; '.join(problems)}")
        else:
            print(f"PASS  {name}")
    if drift and available:
        print(f"Apply the rulesets in .agents/rulesets/ for this mode ({SETUP_STEP}).")
    elif drift:
        print(f"Align the repository settings: merge commits only ({SETUP_STEP}).")
    return 1 if drift else 0


if __name__ == "__main__":
    sys.exit(main())
