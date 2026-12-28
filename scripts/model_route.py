#!/usr/bin/env python3
"""Pick the model tier, effort, and turn budget for one delegated unit of work (#699, #717).

`python3 scripts/model_route.py --unit <kind> (--issue <n> | --pr <n>) [--implemented-tier <t>]
[--runtime <runtime>]` prints three to six lines and exits 0:

    tier: <fast | balanced | default | frontier>
    model: <model>         (only with --runtime; `unmapped (...)` when the map names none)
    effort: <default | low | medium | high>
    turns: <n>             (only when the unit table sets max_turns)
    extra_review: yes      (only when the risk review step is above max_tier)
    reason: <why, naming each rule and guardrail that applied>

`python3 scripts/model_route.py --check-config` checks the risk settings instead (#1139): it
exits 1 naming each `risk_paths` glob that matches no file `git ls-files` lists in the current
directory, a malformed `risk_paths` entry, a `risk_floor` that is not a configured tier, or a
fault of the `models` block (#1175), so a renamed directory cannot silently drop a floor; 0 when
they hold.

The tiers are runtime-neutral and ordered `fast` < `balanced` < `default` < `frontier`. The
units are research, implement, review, fix, rereview, rebase, integrate, and verify.

The runtime map (#1175): `model_routing.models.<runtime>.<tier>` is the one home of each
runtime's model for a tier. The runtimes are the names the agent records use (`claude`,
`antigravity`, `grok`, `neo`); `--runtime agy`, the launcher's name, reads the
`antigravity` entry, and any other value is a usage error. With `--runtime` the router prints
`model: <model>` after the tier, or `model: unmapped (model_routing.models.<runtime>.<tier> is
not set)` when the map names no model for that tier: a missing `models` key (a project
installed before it), a runtime without an entry, a tier without a model, and a malformed
block all read as unmapped, never as an error, and the unit then runs on the session's model.
The map is read whether or not routing is enabled. Without `--runtime` the output has no
`model:` line.

The Grok map (#1389): the template maps `grok` (Grok Build, the launcher's default runtime) to
the ids `grok models` lists, `grok-4.7` for every mapped tier. The router's efforts (`low`, `medium`, `high`) are levels `grok --reasoning-effort`
accepts (the CLI's user guide, `14-headless-mode.md`, line 63), and `default` is the CLI's own
default, for which `scripts/agent_launch.py --effort default` sends no flag. `grok-4.7` has no
effort levels: grok 2.0.15 runs it with the flag, exits 0, and warns "Grok 4.7 has no effort
levels; ignoring --effort/--reasoning-effort high" (a live run of 2026-12-14), so the printed
effort is accepted, and only a model with levels uses it. Cursor support is removed (#1390):
`--runtime cursor` is a usage error, and `--check-config` names a project's leftover `cursor`
entry as an unknown runtime.

Configuration: `.agents/config.json → model_routing` (or `--config <path>`):

- `enabled` (default false). Absent, false, or not an object: the router prints `default` with
  the runtime's default effort and reads nothing from GitHub.
- `tiers`: the tiers the project uses, a subset of the order above (default all four).
  `default` is always available.
- `max_tier` (default `default`): the cap. The router never prints a tier above it. An unknown
  or unconfigured max_tier caps at `default`.
- `thresholds`: `small_max_files` (default 3) and `large_min_lines` (default 300).
- `units`: per unit, `tier`, `effort`, and optionally `max_turns`, over the defaults below.
- `risk_paths` (default empty): a list of `{"glob": ..., "domain": ...}` entries, such as
  `{"glob": "src/auth/**", "domain": "authn"}`. Anything else is unreadable: it disables every
  step-down.
- `risk_floor` (default `default`, capped at max_tier): the least tier of a risky unit.
- `risk_review_step` (default 1): how many tiers a risky review sits above the implementer.
- `models` (default none): per runtime, the model of each tier, such as
  `{"claude": {"fast": "<model>", "default": "<model>"}}` (The runtime map, above).

Features read (all read-only):

- `--issue`: `gh issue view <n> --json body`. The owned paths are the backticked paths on the
  Plan note's `**Owns**:` line; a `**Protected paths**: yes` line, or an owned path under
  `protected_paths`, makes the ticket protected; an owned path under `docs/adr/` or
  `.agents/decisions/`, or "ADR" on the Owns line, marks an ADR; `**Lines**: <n>` or
  `**Estimate**: ~<n> lines` gives the line estimate; `**Risk**: <domain>[, <domain>]` marks
  risk the globs miss.
- `--pr`: `gh pr view <n> --json ...`: the plan of the issue on its body's
  `**Issue Reference**:` line, or else of the sole issue the body closes (`Closes #<n>`), read
  as for `--issue` (several closing references and no Issue Reference line: no plan; a
  reference to another repository's issue, `other/repo#5`, names no plan, even one that
  names this repository by its full name), the
  changed files (protected, ADR, risk, and the production
  lines as the merge helper counts them for max_pr_lines: no tests, no pr_size_exclude path),
  the `CHANGES` verdicts (the merge helper's count; one with a numbered blocking finding is
  substantive), the checks of the head (`scripts/pr_wait.py`'s judgement of each entry), and,
  for `rereview`, the class `scripts/review_delta.py` gives the head against the last
  REVIEWED-HEAD (it fetches from origin into the clone of the current directory).

Rules, in order: the unit's tier (an unknown, unconfigured, or capped tier falls back to
max_tier); a small ticket (at most small_max_files files, no protected path, no ADR, not
large) steps implement and review down one tier; a large one (over large_min_lines production
lines) steps implement, review, and fix up one tier; a `rereview` whose delta is a rewrite is
routed as a `review`. A risky ticket is never small. No step-down applies at all (fail-safe)
when the plan is missing (no Owns line, an owned directory or glob, or a PR that names no
plan issue), the risk settings are unreadable, or a `review` has no `--implemented-tier`. Then the
guardrails:

0. Risk only raises a route. A ticket is risky when an owned path matches a `risk_paths` glob,
   the issue has a `**Risk**:` line, or, for `review`, `rereview`, and `fix` with `--pr`, a
   changed file outside the Owns line matches one ("risk from diff, not in plan"). Then
   `implement`, `review`, `fix`, and a `rereview` of a patch that is not identical route at
   least at risk_floor with effort high ("risk at cap" when the floor is max_tier or above
   it, so the floor sits at the cap), and a
   review at least risk_review_step tiers above the implemented tier (max_tier when none is
   given); when max_tier blocks that step, the router prints `extra_review: yes`.
1. After a substantive `CHANGES`, `fix` and `rereview` stay at least one tier above their
   configured tier (the ticket stays escalated).
2. A `rereview` of an identical patch with every check passed routes to `fast` with effort
   low, unless the latest verdict is a substantive `CHANGES`.
3. The `fix` round answering `CHANGES` number `max_review_iterations` routes to `frontier`
   (`last round before the cap`), or, when frontier is above max_tier or not configured, to
   max_tier with effort high.
4. A protected path keeps `implement` and `review` at `default` or above.
5. A `review` or `rereview` is never below the implement tier of its ticket (#1175): the
   `--implemented-tier` the Lead names, or without one the tier `implement` routes to for the
   same ticket (its unit tier, one up when large, the risk floor, `default` on a protected
   path; never the small-ticket step-down). The one exception is guardrail 2: an identical
   patch was already reviewed, and without `--implemented-tier` it stays at `fast`.
6. Nothing is above max_tier. Units a script fully checks (rebase, verify) keep their low
   effort and turn budget from the table.

The router only reads GitHub and git: it never comments or starts a session. Its one write is
the route record (#1140): after printing a route it appends one `route` line to the agent
records file (`.agents/policy/session_records.py`, through `records_file` and `append_line`):
unit, tier, effort, extra_review, risk class (`path` when an owned path matches a risk glob,
else `line` for a `**Risk**:` line, else `diff` for a risk path only in the PR's diff, else
`none`), risk_domains, issue (the `--issue`, or the plan issue of the `--pr`), pr, head (the
PR's head), sprint (the sprint key as text, `15` or `15d` for a lettered sprint, #1713: from
the PR's base, else the issue's `**Ticket branch**:` line, else the branch checked out here),
branch, and reason. `scripts/agent_records.py` reports those records
as escape rates by tier and risk class. `"agent_records": false` writes none; a record that
cannot be written is skipped silently and never changes the route, its output, or the exit
code. A call that prints no route (an error) writes no record. Nothing reads the records back
into a route: no logged data lowers a floor.

Exit codes: 0 a route was printed (or the config checked); 1 gh or git failed, the config file
is not JSON, or `--check-config` found a fault; 2 usage error.
"""
import argparse
import json
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / ".agents" / "policy"))
import agent_merge  # noqa: E402
import agent_records  # noqa: E402
import pr_wait  # noqa: E402
import review_delta  # noqa: E402
import session_records  # noqa: E402

DEFAULT_CONFIG = Path(__file__).resolve().parent.parent / ".agents" / "config.json"
ORDER = ("fast", "balanced", "default", "frontier")
EFFORTS = ("default", "low", "medium", "high")
DEFAULT_TIER = "default"
DEFAULT_THRESHOLDS = {"small_max_files": 3, "large_min_lines": 300}
DEFAULT_UNITS = {
    "research": {"tier": "balanced", "effort": "medium"},
    "implement": {"tier": "default", "effort": "high", "max_turns": 200},
    "review": {"tier": "default", "effort": "high"},
    "fix": {"tier": "default", "effort": "medium"},
    "rereview": {"tier": "default", "effort": "medium"},
    "rebase": {"tier": "fast", "effort": "low", "max_turns": 30},
    "integrate": {"tier": "default", "effort": "medium"},
    "verify": {"tier": "fast", "effort": "low", "max_turns": 30},
}
UNITS = tuple(DEFAULT_UNITS)
# The runtimes `model_routing.models` may map (#1175): the names the agent records carry in
# their `runtime` field. The launcher (scripts/agent_launch.py) calls Antigravity `agy`.
RUNTIMES = ("claude", "antigravity", "grok", "neo")
RUNTIME_ALIASES = {"agy": "antigravity"}
SCRIPT_CHECKED = ("rebase", "verify")  # a helper script decides their outcome
ADR_DIRS = ("docs/adr/", ".agents/decisions/")
PR_FIELDS = "baseRefName,headRefOid,files,comments,reviews,statusCheckRollup,body"
OWNS = re.compile(r"^\s*-?\s*\*\*Owns\*\*:(.*)$", re.MULTILINE)
PROTECTED_LINE = re.compile(r"^\s*-?\s*\*\*Protected paths\*\*:\s*yes\b", re.MULTILINE | re.I)
RISK_LINE = re.compile(r"^\s*-?\s*\*\*Risk\*\*:(.*)$", re.MULTILINE | re.I)
RISK_DOMAIN = re.compile(r"\s*`?([A-Za-z][\w-]*)")
NO_RISK = ("none", "no", "n/a")
CLOSES = re.compile(r"\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)\s+#(\d+)\b", re.I)
# A `#<n>` right after a repository name (`other/repo#5`) is another repository's issue.
ISSUE_REFERENCE = re.compile(r"^\s*-?\s*\*\*Issue Reference\*\*:[^\n]*?(?<![\w./-])#(\d+)",
                             re.MULTILINE | re.I)
GLOB_CHARS = ("*", "?", "[")
DEFAULT_RISK_REVIEW_STEP = 1
RISK_UNITS = ("implement", "review", "fix", "rereview")  # rereview: not an identical patch
DIFF_RISK_UNITS = ("review", "rereview", "fix")
TICKET_BRANCH = re.compile(r"^\s*-?\s*\*\*Ticket branch\*\*:\s*`?([^`\s]+)", re.MULTILINE)
ROUTE_REASON_LIMIT = 1000
ESTIMATE = re.compile(r"\*\*(?:Lines|Estimate)\*\*:\s*~?(\d+)", re.I)
BACKTICKED = re.compile(r"`([^`\s]+)`")
FINDING = re.compile(r"^\s*\d+\.\s+\S", re.MULTILINE)


class RouteError(Exception):
    """gh or git failed, or the config cannot be read."""


class Parser(argparse.ArgumentParser):
    def error(self, message):
        self.print_usage(sys.stderr)
        print(f"model_route: {message}", file=sys.stderr)
        sys.exit(2)


def positive(text):
    if not text.isdigit() or int(text) == 0:
        raise argparse.ArgumentTypeError(f"{text!r} is not an issue or PR number")
    return text


def load_config(path):
    try:
        text = Path(path).read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except OSError as error:
        raise RouteError(f"cannot read {path}: {error}")
    try:
        config = json.loads(text)
    except ValueError as error:
        raise RouteError(f"{path} is not JSON: {error}")
    return config if isinstance(config, dict) else {}


def gh_json(*args):
    try:
        return json.loads(pr_wait.gh(*args))
    except pr_wait.GhError as error:
        raise RouteError(str(error))
    except ValueError as error:
        raise RouteError(f"`gh {' '.join(args[:2])}` returned malformed JSON: {error}")


class Tiers:
    """The configured tiers under the cap, and the reasons each step gives."""

    def __init__(self, block, reasons):
        listed = block.get("tiers")
        if not isinstance(listed, list):
            listed = list(ORDER)
        self.configured = {tier for tier in listed if tier in ORDER} | {DEFAULT_TIER}
        unknown = [tier for tier in listed if tier not in ORDER]
        if unknown:
            reasons.append(f"unknown tiers {unknown} ignored")
        cap = block.get("max_tier", DEFAULT_TIER)
        if cap not in self.configured:
            reasons.append(f"max_tier {cap!r} is unknown or not configured: the cap is "
                           f"{DEFAULT_TIER}")
            cap = DEFAULT_TIER
        self.cap = cap

    def rank(self, tier):
        return ORDER.index(tier)

    def resolve(self, tier, what):
        """`tier`, or the cap with the fallback named when it is unknown, unconfigured, or
        above the cap; (tier, reason or None)."""
        if tier not in ORDER or tier not in self.configured:
            return self.cap, (f"{what} tier {tier!r} is unknown or not configured: falls back "
                              f"to max_tier {self.cap}")
        if self.rank(tier) > self.rank(self.cap):
            return self.cap, (f"{what} tier {tier} is above max_tier {self.cap}: falls back to "
                              f"max_tier {self.cap}")
        return tier, None

    def step(self, tier, direction):
        """The next configured tier up (+1) or down (-1), never above the cap."""
        index = self.rank(tier) + direction
        while 0 <= index < len(ORDER):
            if ORDER[index] in self.configured and index <= self.rank(self.cap):
                return ORDER[index]
            index += direction
        return tier

    def lowest(self):
        return min(self.configured, key=self.rank)

    def at_least(self, tier, floor):
        """`tier` raised to `floor`, the floor itself capped."""
        floor = floor if self.rank(floor) <= self.rank(self.cap) else self.cap
        return floor if self.rank(tier) < self.rank(floor) else tier


def unit_settings(block, unit):
    units = block.get("units") if isinstance(block.get("units"), dict) else {}
    settings = dict(DEFAULT_UNITS[unit])
    if isinstance(units.get(unit), dict):
        settings.update(units[unit])
    return settings


def threshold(block, key):
    values = block.get("thresholds") if isinstance(block.get("thresholds"), dict) else {}
    value = values.get(key, DEFAULT_THRESHOLDS[key])
    return value if isinstance(value, int) and not isinstance(value, bool) else \
        DEFAULT_THRESHOLDS[key]


def protected(paths, config):
    try:
        entries = agent_merge.protected_entries(config)
    except agent_merge.Refused:
        entries = agent_merge.DEFAULT_PROTECTED_PATHS
    return any(agent_merge.is_protected(path, entry) for path in paths for entry in entries)


def is_adr(paths):
    return any(path.startswith(ADR_DIRS) for path in paths)


def risk_domains(body):
    """The domains of the `**Risk**:` line, `[]` without one or for `none`."""
    line = RISK_LINE.search(body)
    if not line:
        return []
    domains = []
    for part in line.group(1).split(","):
        match = RISK_DOMAIN.match(part)
        if match and match.group(1).lower() not in NO_RISK and match.group(1) not in domains:
            domains.append(match.group(1))
    return domains


def read_plan(body, config):
    """The plan an issue body states: owned paths (None without an Owns line), the fault
    that makes it unfit for a step-down (or None), and the risk line's domains."""
    owns = OWNS.search(body)
    paths = []
    if owns:
        paths = [token for token in BACKTICKED.findall(owns.group(1))
                 if "/" in token or re.search(r"\.\w+$", token)]
    fault = None
    if not owns:
        fault = "no Owns line"
    elif any(path.endswith("/") or any(c in path for c in GLOB_CHARS) for path in paths):
        fault = "an owned directory or glob"
    estimate = ESTIMATE.search(body)
    ticket_branch = TICKET_BRANCH.search(body)
    return {
        "ticket_branch": ticket_branch.group(1) if ticket_branch else None,
        "files": len(paths) if owns else None,
        "protected": bool(PROTECTED_LINE.search(body)) or protected(paths, config),
        "adr": is_adr(paths) or bool(owns and re.search(r"\bADR\b", owns.group(1))),
        "lines": int(estimate.group(1)) if estimate else None,
        "owned": paths if owns else None,
        "plan_fault": fault,
        "risk_line": risk_domains(body),
    }


def issue_body(number):
    return gh_json("issue", "view", number, "--json", "body").get("body") or ""


def issue_features(number, config):
    features = read_plan(issue_body(number), config)
    features.update({"changed": [], "changes": 0, "substantive": False,
                     "latest_substantive": False, "issue": int(number), "head": None,
                     "base": None})
    return features


def pr_lines(files, config):
    try:
        excludes = agent_merge.size_excludes(config)
    except agent_merge.Refused:
        excludes = list(agent_merge.DEFAULT_PR_SIZE_EXCLUDE)
    lines = 0
    for entry in files:
        path = entry.get("path") or ""
        if agent_merge.TEST_PATH.search(path):
            continue
        if any(agent_merge.glob_match(path, pattern) for pattern in excludes):
            continue
        lines += (entry.get("additions") or 0) + (entry.get("deletions") or 0)
    return lines


def checks_green(checks):
    """Every entry of the head's rollup passed, and the Quality Gate really ran."""
    return bool(checks) and not pr_wait.gate_not_run(checks) and all(
        pr_wait.outcome(check) == "passed" for check in checks)


def plan_issue(body):
    """(issue number, None) of the issue whose plan a PR follows, or (None, fault).

    The `**Issue Reference**:` line names it; without that line, a sole closing reference
    does. A body that closes several issues without the line has no plan (fail-safe): its
    Goal often names the upstream issue before the ticket."""
    reference = ISSUE_REFERENCE.search(body)
    if reference:
        return reference.group(1), None
    closes = unique(CLOSES.findall(body))
    if len(closes) == 1:
        return closes[0], None
    if closes:
        named = ", ".join(f"#{n}" for n in closes)
        return None, (f"no plan: the PR closes several issues ({named}) and no Issue "
                      f"Reference line")
    return None, "no Owns line: the PR closes no issue"


def pr_features(number, config):
    pr = gh_json("pr", "view", number, "--json", PR_FIELDS)
    if not isinstance(pr, dict):
        raise RouteError(f"`gh pr view {number}` returned no object")
    files = [entry for entry in pr.get("files") or [] if isinstance(entry, dict)]
    paths = [entry.get("path") or "" for entry in files]
    pr.setdefault("comments", [])
    pr.setdefault("reviews", [])
    verdicts = agent_merge.verdicts_of(pr)
    changes = [body for _, body, kind, _ in verdicts if kind == "CHANGES"]
    latest = verdicts[-1] if verdicts else None
    reviewed = agent_merge.REVIEWED_HEAD.search(latest[1]) if latest else None
    issue, fault = plan_issue(pr.get("body") or "")
    if issue:
        plan = read_plan(issue_body(issue), config)
    else:
        plan = {"owned": None, "plan_fault": fault, "risk_line": []}
    head = pr.get("headRefOid")
    return {
        "pr": int(number),
        "issue": int(issue) if issue else None,
        "head": head if isinstance(head, str) else None,
        "base": pr.get("baseRefName") if isinstance(pr.get("baseRefName"), str) else None,
        "ticket_branch": plan.get("ticket_branch"),
        "owned": plan["owned"],
        "plan_fault": plan["plan_fault"],
        "risk_line": plan["risk_line"],
        "changed": paths,
        "files": len(paths),
        "protected": protected(paths, config),
        "adr": is_adr(paths),
        "lines": pr_lines(files, config),
        "changes": len(changes),
        "substantive": any(FINDING.search(body) for body in changes),
        "latest_substantive": bool(latest and latest[2] == "CHANGES"
                                   and FINDING.search(latest[1])),
        "reviewed": reviewed.group(1) if reviewed else None,
        "green": checks_green(pr.get("statusCheckRollup") or []),
    }


def risk_config(block, tiers):
    """(entries, floor, step, faults) of the risk settings; a fault makes them unreadable,
    which disables every step-down."""
    faults = []
    entries = block.get("risk_paths")
    if entries is None:
        entries = []
    if not (isinstance(entries, list) and all(
            isinstance(entry, dict) and isinstance(entry.get("glob"), str) and entry["glob"]
            and isinstance(entry.get("domain"), str) and entry["domain"]
            for entry in entries)):
        faults.append("risk_paths is not a list of {glob, domain} entries")
        entries = []
    floor = block.get("risk_floor", DEFAULT_TIER)
    if floor not in ORDER or floor not in tiers.configured:
        faults.append(f"risk_floor {floor!r} is not a configured tier: the floor is max_tier "
                      f"{tiers.cap}")
        floor = tiers.cap
    step = block.get("risk_review_step", DEFAULT_RISK_REVIEW_STEP)
    if not isinstance(step, int) or isinstance(step, bool) or step < 0:
        faults.append(f"risk_review_step {step!r} is not a whole number: the step is "
                      f"{DEFAULT_RISK_REVIEW_STEP}")
        step = DEFAULT_RISK_REVIEW_STEP
    return entries, floor, step, faults


def matches(paths, entries):
    """[(path, domain)] of each path a risk glob matches."""
    return [(path, entry["domain"]) for path in paths for entry in entries
            if agent_merge.glob_match(path, entry["glob"])]


def unique(items):
    return list(dict.fromkeys(items))


def tracked_files(cwd):
    """The paths `git ls-files` lists in `cwd`."""
    try:
        result = subprocess.run(["git", "ls-files", "-z"], cwd=cwd, capture_output=True,
                                text=True, check=False)
    except OSError as error:
        raise RouteError(f"cannot run git: {error}")
    if result.returncode != 0:
        raise RouteError(f"`git ls-files` failed: {result.stderr.strip()}")
    return [path for path in result.stdout.split("\0") if path]


def runtime_key(runtime):
    """The `model_routing.models` key of a `--runtime` value."""
    return RUNTIME_ALIASES.get(runtime, runtime)


def runtime_models(config, runtime):
    """{tier: model} of `runtime` in `model_routing.models`; {} when the block, the key, or
    the runtime's entry is missing or malformed (no runtime mapped, never an error)."""
    block = config.get("model_routing")
    models = block.get("models") if isinstance(block, dict) else None
    entry = models.get(runtime_key(runtime)) if isinstance(models, dict) else None
    if not isinstance(entry, dict):
        return {}
    return {tier: model.strip() for tier, model in entry.items()
            if tier in ORDER and isinstance(model, str) and model.strip()}


def model_line(config, runtime, tier):
    """The `model:` line of a route on `tier` for `runtime`."""
    model = runtime_models(config, runtime).get(tier)
    if model:
        return f"model: {model}"
    return f"model: unmapped (model_routing.models.{runtime_key(runtime)}.{tier} is not set)"


def models_faults(block):
    """The faults of `model_routing.models`, each a line to print; [] without the key."""
    models = block.get("models")
    if models is None:
        return []
    if not isinstance(models, dict):
        return ["models is not an object of runtime entries"]
    faults = []
    for runtime, entry in models.items():
        if runtime not in RUNTIMES:
            faults.append(f"models names an unknown runtime {runtime!r} (runtimes: "
                          f"{', '.join(RUNTIMES)})")
        elif not isinstance(entry, dict):
            faults.append(f"models.{runtime} is not an object of tier: model pairs")
        else:
            for tier, model in entry.items():
                if tier not in ORDER:
                    faults.append(f"models.{runtime}.{tier} names an unknown tier (tiers: "
                                  f"{', '.join(ORDER)})")
                elif not (isinstance(model, str) and model.strip()):
                    faults.append(f"models.{runtime}.{tier} is not a model name")
    return faults


def models_warnings(config):
    """The notices of the runtime map, each a line to print; [] unless routing is on and the
    config maps no runtime (a project that turned routing on before #1175 and updated): its
    units then run on the session's model. Not a fault: the config is valid."""
    block = config.get("model_routing")
    if isinstance(block, dict) and block.get("enabled") is True and not block.get("models"):
        return ["model_routing is enabled but model_routing.models maps no runtime: each unit "
                "runs on the session's model; add the map of the runtime in use (agent-delivery "
                "Section 8)"]
    return []


def check_config(config, cwd):
    """The faults of the risk settings and of the runtime map, each a line to print; [] when
    they hold."""
    block = config.get("model_routing")
    if not isinstance(block, dict):
        return []
    tiers = Tiers(block, [])
    entries, _, _, faults = risk_config(block, tiers)
    if entries:
        tracked = tracked_files(cwd)
        for entry in entries:
            if not any(agent_merge.glob_match(path, entry["glob"]) for path in tracked):
                faults.append(f"risk_paths glob {entry['glob']!r} ({entry['domain']}) matches "
                              f"no tracked file")
    return faults + models_faults(block)


def implement_tier(block, tiers, large, risky, risk_floor, protected_path):
    """The tier `implement` routes to for the same ticket, without the small-ticket step-down:
    the floor of a review whose implementer's tier the Lead did not name (#1175)."""
    tier, _ = tiers.resolve(unit_settings(block, "implement").get("tier"), "implement")
    if large:
        tier = tiers.step(tier, +1)
    if risky:
        tier = tiers.at_least(tier, risk_floor)
    if protected_path:
        tier = tiers.at_least(tier, DEFAULT_TIER)
    return tier


def delta_class(number, since):
    try:
        lines = review_delta.report(number, since)
    except review_delta.DeltaError as error:
        raise RouteError(f"review_delta: {error}")
    return lines[0].split(":", 1)[0]


def route(args, config, facts=None):
    """(tier, effort, turns, extra_review, reasons). `facts`, a dict, receives what the route
    record names beyond the printed route: risk, risk_domains, issue, pr, head, and the
    branches that name the sprint."""
    facts = {} if facts is None else facts
    facts.update(risk="none", risk_domains=[], issue=int(args.issue) if args.issue else None,
                 pr=int(args.pr) if args.pr else None, head=None, base=None,
                 ticket_branch=None)
    block = config.get("model_routing")
    if not isinstance(block, dict):
        return DEFAULT_TIER, "default", None, False, ["model_routing is absent: the default tier"]
    if block.get("enabled") is not True:
        return DEFAULT_TIER, "default", None, False, [
            "model_routing is disabled: the default tier"]
    reasons = []
    tiers = Tiers(block, reasons)
    entries, risk_floor, risk_step, risk_faults = risk_config(block, tiers)
    reasons.extend(risk_faults)
    features = (pr_features(args.pr, config) if args.pr else issue_features(args.issue, config))
    facts.update({key: features.get(key) for key in ("issue", "head", "base", "ticket_branch")})
    unit = args.unit
    delta = None
    if unit == "rereview" and features.get("reviewed"):
        delta = delta_class(args.pr, features["reviewed"])
        reasons.append(f"review_delta: {delta}")
    elif unit == "rereview":
        reasons.append("no earlier REVIEWED-HEAD: no delta to measure")
    table_unit = "review" if delta == "rewrite" else unit
    if table_unit != unit:
        reasons.append("a rewrite is routed as a full review")
    settings = unit_settings(block, table_unit)
    tier, fallback = tiers.resolve(settings.get("tier"), table_unit)
    reasons.append(f"{table_unit} unit tier {tier}" if not fallback else fallback)
    base = tier
    effort = settings.get("effort", "default")
    if effort not in EFFORTS:
        reasons.append(f"unknown effort {effort!r}: the runtime default")
        effort = "default"
    turns = settings.get("max_turns")
    if not (isinstance(turns, int) and not isinstance(turns, bool) and turns > 0):
        turns = None
    if unit in SCRIPT_CHECKED:
        reasons.append("fully checked by a script: low effort and turn budget from the table")

    owned = features["owned"] or []
    owned_risk = matches(owned, entries)
    plan_risk = unique([domain for _, domain in owned_risk] + features["risk_line"])
    diff_risk = []
    if args.pr and unit in DIFF_RISK_UNITS:
        diff_risk = matches([path for path in features["changed"] if path not in owned],
                            entries)
    risky = bool(plan_risk or diff_risk)
    facts["risk"] = ("path" if owned_risk else "line" if features["risk_line"]
                     else "diff" if diff_risk else "none")
    facts["risk_domains"] = unique(plan_risk + [domain for _, domain in diff_risk])

    blockers = [fault for fault in [features["plan_fault"]] if fault]
    if risk_faults:
        blockers.append("the risk settings are unreadable")
    if unit == "review" and not args.implemented_tier:
        blockers.append("no --implemented-tier")

    files, lines = features["files"], features["lines"]
    large = lines is not None and lines > threshold(block, "large_min_lines")
    small = (files is not None and 0 < files <= threshold(block, "small_max_files")
             and not features["protected"] and not features["adr"] and not large
             and not risky)
    if large and unit in ("implement", "review", "fix"):
        tier = tiers.step(tier, +1)
        reasons.append(f"large ticket ({lines} production lines): one tier up")
    elif small and unit in ("implement", "review") and not fallback and blockers:
        reasons.append(f"small ticket, but no step-down: {'; '.join(blockers)}")
    elif small and unit in ("implement", "review") and not fallback:
        tier = tiers.step(tier, -1)
        reasons.append(f"small ticket ({files} files, no protected path or ADR): one tier down")

    if features["substantive"] and unit in ("fix", "rereview"):
        raised = tiers.at_least(tier, tiers.step(base, +1))
        reasons.append("a substantive CHANGES keeps the ticket escalated")
        tier = raised

    script_checked_patch = False
    if (unit == "rereview" and delta == "identical" and features.get("green")
            and not features["latest_substantive"]):
        tier, effort, script_checked_patch = tiers.lowest(), "low", True
        reasons.append("identical patch and every check passed: fully checked by a script")
    elif unit == "rereview" and delta == "identical":
        reasons.append("identical patch, but a check did not pass or the latest CHANGES stands")

    cap_rounds = config.get("max_review_iterations")
    cap_rounds = (agent_merge.DEFAULT_MAX_REVIEW_ITERATIONS if not isinstance(cap_rounds, int)
                  else cap_rounds)
    if unit == "fix" and cap_rounds > 0 and features["changes"] == cap_rounds:
        if "frontier" not in tiers.configured:
            tier, effort = tiers.cap, "high"
            reasons.append(f"last round before the cap: frontier is not configured, so "
                           f"max_tier {tiers.cap} with effort high")
        elif tiers.rank("frontier") > tiers.rank(tiers.cap):
            tier, effort = tiers.cap, "high"
            reasons.append(f"last round before the cap: frontier is above max_tier "
                           f"{tiers.cap}, so max_tier with effort high")
        else:
            tier = "frontier"
            reasons.append("last round before the cap")
    elif unit == "fix" and features["changes"] > cap_rounds:
        reasons.append(f"{features['changes']} CHANGES exceed max_review_iterations "
                       f"({cap_rounds}): the maintainer decides")

    extra_review = False
    if risky and unit in RISK_UNITS and not (unit == "rereview" and delta == "identical"):
        floor = min(risk_floor, tiers.cap, key=tiers.rank)
        tier, effort = tiers.at_least(tier, floor), "high"
        if plan_risk:
            reasons.append(f"risk floor ({', '.join(plan_risk)}): at least {floor}, "
                           f"effort high")
        if diff_risk:
            named = ", ".join(f"{path}: {domain}" for path, domain in diff_risk)
            reasons.append(f"risk from diff, not in plan ({named}): at least {floor}, "
                           f"effort high")
        if tiers.rank(risk_floor) >= tiers.rank(tiers.cap):
            reasons.append("risk at cap: effort high")
        if table_unit == "review":
            implemented = args.implemented_tier or tiers.cap
            target = tiers.rank(implemented) + risk_step
            above = [name for name in ORDER if name in tiers.configured
                     and target <= tiers.rank(name) <= tiers.rank(tiers.cap)]
            if above:
                tier = tiers.at_least(tier, above[0])
                reasons.append(f"risk review step: at least {above[0]}, {risk_step} above "
                               f"the implemented tier {implemented}")
            else:
                tier, extra_review = tiers.at_least(tier, tiers.cap), True
                reasons.append(f"risk review step: {risk_step} above the implemented tier "
                               f"{implemented} is above max_tier {tiers.cap}: extra_review")
            if not args.implemented_tier:
                reasons.append("no --implemented-tier: it counts as max_tier")

    if features["protected"] and unit in ("implement", "review"):
        if tiers.rank(tier) < tiers.rank(DEFAULT_TIER):
            tier = tiers.at_least(tier, DEFAULT_TIER)
            reasons.append(f"protected path guardrail: at least {DEFAULT_TIER}")
        else:
            reasons.append("protected path: already at default or above")

    if args.implemented_tier and unit in ("review", "rereview"):
        floor = tiers.at_least(tier, args.implemented_tier)
        if floor != tier:
            tier = floor
            reasons.append(f"implemented-tier guardrail: a review is never below the "
                           f"implementer's tier ({args.implemented_tier}, capped at "
                           f"{tiers.cap})")
    elif unit in ("review", "rereview") and not args.implemented_tier \
            and not script_checked_patch:
        # No tier was named for the implementer: the floor is the tier the ticket's
        # `implement` routes to, before any small-ticket step-down (#1175).
        implement = implement_tier(block, tiers, large, risky, risk_floor,
                                   features["protected"])
        floor = tiers.at_least(tier, implement)
        if floor != tier:
            tier = floor
            reasons.append(f"implement-tier guardrail: a review is never below the ticket's "
                           f"implement tier ({implement})")

    if tiers.rank(tier) > tiers.rank(tiers.cap):
        tier = tiers.cap
        reasons.append(f"capped at max_tier {tiers.cap}")
    return tier, effort, turns, extra_review, reasons


def route_sprint(facts, branch):
    """The sprint key (text: `15`, `15d`) of the sprint a route belongs to: the PR's base,
    the issue's ticket branch, or `branch`."""
    for name in (facts.get("base"), facts.get("ticket_branch"), branch):
        found = agent_records.sprint_of(name)
        if found is not None:
            return found
    return None


def record_route(start, config, unit, tier, effort, extra_review, reasons, facts):
    """Append one route record to the agent records file (#1140); True when written.

    Best effort, like every agent record: `"agent_records": false` writes nothing, and any
    error is swallowed, so the route, its output, and its exit code never depend on it."""
    try:
        if not session_records.enabled(config):
            return False
        path = session_records.records_file(start)
        if path is None:
            return False
        main = session_records.main_checkout(start)
        if main is not None and path == main.joinpath(session_records.RECORDS_FILE):
            base, parts = main, session_records.RECORDS_FILE.parent.parts
        else:  # the AGENT_RECORDS_FILE override: its directory must exist
            base, parts = path.parent, ()
        branch = session_records.branch_of(start)
        record = {
            "record": "route", "v": session_records.FORMAT,
            "time": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "runtime": None, "agent_type": None, "agent_id": None, "branch": branch,
            "unit": unit, "tier": tier, "effort": effort, "extra_review": bool(extra_review),
            "risk": facts.get("risk", "none"), "risk_domains": list(facts.get("risk_domains", [])),
            "issue": facts.get("issue"), "pr": facts.get("pr"), "head": facts.get("head"),
            "sprint": route_sprint(facts, branch),
            "reason": session_records.bounded("; ".join(reasons), ROUTE_REASON_LIMIT),
        }
        line = (json.dumps(record, ensure_ascii=False) + "\n").encode("utf-8")
        return session_records.append_line(base, parts, path.name, line,
                                           session_records.MAX_BYTES)
    except Exception:  # noqa: BLE001 - a route record is best effort by contract
        return False


def run_check_config(path):
    try:
        config = load_config(path)
        faults = check_config(config, Path.cwd())
    except RouteError as error:
        print(f"model_route: {error}", file=sys.stderr)
        return 1
    for warning in models_warnings(config):
        print(f"model_route: warning: {warning}", file=sys.stderr)
    for fault in faults:
        print(f"model_route: {fault}", file=sys.stderr)
    if faults:
        return 1
    print("model_route: the risk settings hold")
    return 0


def main(argv=None):
    parser = Parser(description="Pick a delegated unit's model tier, effort, and turn budget "
                                "under model_routing.max_tier, and record the route.")
    parser.add_argument("--unit", choices=UNITS)
    target = parser.add_mutually_exclusive_group()
    target.add_argument("--issue", type=positive, help="the ticket issue number")
    target.add_argument("--pr", type=positive, help="the pull request number")
    parser.add_argument("--implemented-tier", choices=ORDER,
                        help="the tier that wrote the head under review")
    parser.add_argument("--runtime", choices=RUNTIMES + tuple(RUNTIME_ALIASES),
                        help="also print the model model_routing.models maps the tier to")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--check-config", action="store_true",
                        help="check the risk settings against the tracked files instead")
    args = parser.parse_args(argv)
    if args.check_config:
        return run_check_config(args.config)
    if args.unit is None:
        parser.error("the following arguments are required: --unit")
    if not (args.issue or args.pr):
        parser.error("one of the arguments --issue --pr is required")
    facts = {}
    try:
        config = load_config(args.config)
        tier, effort, turns, extra_review, reasons = route(args, config, facts)
    except RouteError as error:
        print(f"model_route: {error}", file=sys.stderr)
        return 1
    lines = [f"tier: {tier}"]
    if args.runtime:
        lines.append(model_line(config, args.runtime, tier))
    lines.append(f"effort: {effort}")
    if turns is not None:
        lines.append(f"turns: {turns}")
    if extra_review:
        lines.append("extra_review: yes")
    lines.append(f"reason: {'; '.join(reasons)}")
    print("\n".join(lines))
    sys.stdout.flush()
    record_route(Path.cwd(), config, args.unit, tier, effort, extra_review, reasons, facts)
    return 0


if __name__ == "__main__":
    sys.exit(main())
