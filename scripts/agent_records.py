#!/usr/bin/env python3
"""Summarise the agent records (#584): sessions per role, outcomes, and policy denials.

The policy adapters append each deny or ask, and the subagent hooks each subagent's start and
stops, to `.agents/state/agent_records.jsonl` in the main checkout (`.agents/policy/
session_records.py` documents the format). This script reads that file and prints, for one
sprint or since a date:

- sessions per role (agent type): how many, their last outcome (stopped, open, or
  lead_stopped), how many stops the process guard or the stop gate blocked, and the minutes
  from first start to final stop of the sessions that are not open; each role's p50 and p90
  duration over timed sessions, or the default for that role when fewer than five timed
  sessions exist (for the stalled-session threshold in `agent-delivery` Section 7);
- open sessions, each possibly stopped at its turn cap (no stop hook fires there, #936): a
  session is open when its latest start or stop record is a start (a session with no stop, or
  a resumed one) or a stop the stop gate or process guard blocked, and no `lead_stop` record
  is after it. The same timestamp is not after: file order breaks that tie, so a start written
  in the same second as a `lead_stop`, and after it, resumed the session (#1037). Turn warnings
  with no start or stop are listed open too. The outcome `open` follows the same rule, and a
  later `lead_stop` makes it `lead_stopped`. Each open session shows its `turn_warning`
  records; then turn warnings per role, and the sessions the Lead recorded as stopped
  (`lead_stop` records, #937 item 7) with the checkout each record was written from. Minutes
  run to the final stop, or to the `lead_stop` when that closed a blocked stop;
- policy decisions: denies and asks, denials per command word, per reason, and per role, and
  the most denied commands;
- deny redos per role (#1238): the stop hook's `deny_redo` records, each counted in the sprint
  its branch names, else in its session's, as a decision is; they join no session;
- route escapes by tier and risk class (#1111, #1140): the `route` records
  `scripts/model_route.py` appends, one per routing call, against the verdicts the policy hook
  records for reviewer agents (`<git common dir>/agents/verdicts.jsonl`, template ADR 0014).
  A route is tied to a PR when it names one, or names an issue that another route record ties
  to a PR. A verdict belongs to a PR when its head matches (either a prefix of the other) a head
  a route record of that PR names. A tied route is followed when a route record names a head of
  its PR, and unjudged otherwise (the router records no head with `model_routing.enabled`
  false, #1283): no verdict can be read against it, so it counts in neither the escapes nor
  the rate, and a row with no followed route shows its rate as n/a. A followed route escaped
  when a `CHANGES` verdict on its PR is recorded at or after the route's time; for a `review`
  or `rereview` route, its own verdict (the first at or after it on the head it routed) does
  not count. The head and issue-to-PR links come from every route record; `--since` limits
  only the routes counted, so a later route keeps the PR link an earlier one gave it. Each row
  gives the routes, those followed, those unjudged, those escaped, the escape rate (escaped
  over followed), and the later `CHANGES` verdicts. The report cannot see a fix after the
  merge, a verdict the hook did not record (a maintainer's review, or one on a head no route
  names), a PR whose head no route record names (its routes are unjudged), or the findings
  inside a verdict: it counts verdicts, not numbered findings. Nothing in it changes a route
  or lowers a floor; the router never reads it;
- the model of each session and launch (#1173): the models a session's stop records name
  (`model` and `models`, read from the subagent's transcript), and for a role launched with
  `scripts/agent_launch.py` the requested model of its launch record and the model its
  status reports, each against the model `model_routing.models.<runtime>.<tier>` of
  `.agents/config.json` maps for the tier the session was routed to. The runtime is the one
  the record names: a launch row written before #1389 names `cursor` and is compared only with
  a `cursor` entry, never with the `grok` map of the launches that followed, and a reported
  model `unknown` (a Grok stream that knew none) is no model. A session matched to
  its route by head, or a launch matched by its pull request, is flagged (`MISMATCH`) when
  a recorded model differs from that mapped model. A session matched only by time is never
  flagged: the records hold no key shared by a route and its session (#1362), so with
  routes no session followed, sessions that were never routed, and dispatches that were
  held, the tier matched by time is a best guess. The report shows that tier and, when a
  recorded model differs from its mapped model, the softer mark `differs from the tier
  matched by time`, counted per role on a line of its own (`model_time_differences` in
  JSON, `model_differs_by_time` in CSV) and never among the mismatches. Each row of the
  JSON names its kind of match (`match`: `head`, `launch`, `time`, or null). Names are compared
  ignoring case: the mapped name must be the recorded id itself, or a run of whole segments
  of it (a segment is a run of letters and digits), so `opus` and `claude-opus-5` match
  `claude-opus-5-5` and `opus` does not match `claude-opusplan-1`. The limits: an alias
  cannot tell two versions of a model apart, and a runtime that reports a display name
  instead of the mapped slug is flagged.
  A session is matched to a route of its role's units (`implement`, `fix`, and `rebase` are
  the implementer's, `review` and `rereview` the reviewer's, `integrate` the integrator's,
  `verify` the verifier's, `research` the researcher's) by head when a route names the HEAD
  one of its stops recorded (a review of that head), the latest such route at or before its
  first start (a later route for the same head is another review's); else by time:
  the routes recorded in the 60 minutes (`ROUTE_WAIT_MINUTES`) before its first start that
  no earlier session of the role took. The Lead routes a unit right before it starts its
  session, so an older route was followed by no session and is ignored; a session whose
  first record is more than that after its route (a runtime that records no start, a
  dispatch held for over an hour) is not matched to it. The records name no session in a
  route, so when several routes wait (the Lead routed several tickets, then started their
  sessions) the tier is shown only when they all name the same one, and each route is
  matched to one session. Which route an earlier session took is unknown: once a session
  has taken one of the routes that waited together, their tiers all stay in that
  comparison, an old route's too, until no route waits. A route or a session's first
  record without a readable time matches nothing by time. A launch is matched to the
  latest route of its role's units for its PR at or before its launch, on its head when
  the route names one.
  What cannot be matched: a session with no route of its role in that window, a session started
  after the waiting routes were all taken, routes that wait with different tiers, and a
  launch whose PR no earlier route names. Routes are matched over the sessions of all the
  records: `--sprint` and `--since` choose the rows that are shown and never move a route
  to another session. With no matched route, no map entry for the
  runtime and tier, or no recorded model, the report says `unknown` and flags nothing. A
  role routed to a tier the map names a model for, with no model recorded (a launch with no
  requested and no reported model, a session whose stop names none), is no mismatch: it
  is marked `model not recorded` and counted per role on a line of its own, a routed tier
  with no proof that it ran. A session that has not stopped has recorded no model yet: it
  is marked `still running` and is not in that count;
- session records without an agent id (#1221): a Grok Build subagent whose payload names no
  `subagentId` is recorded with a null agent id. Such records are counted per role, starts
  and stops apart, and never joined into a session, so two concurrent subagents are never
  one session; they take no part in the sessions, durations, or models above. Records
  written before #1221 hold the Grok `sessionId` as the agent id and are read as before.

A record belongs to a sprint by the branch it was written on (`feat/sprint-<N>-...`,
`<type>/ticket-<N>.<M>-...`) or by its worktree path. A session whose own records name no
sprint, such as one on the runtime's `worktree-agent-<id>` branch, belongs to the sprint of the
first of: a row for its agent id in the `## Sessions` table of `docs/tasks/sprint-<N>.md`, a
`lead_stop` record for it (written on the Lead's sprint branch; the table comes first because
a stop recorded late from the next sprint's branch names that sprint), a decision its agent
made on a sprint or ticket branch. A deny written on no such branch belongs to the sprint of its agent's
session. Token totals are not in the records: Claude Code exports them through OpenTelemetry
(https://code.claude.com/docs/en/monitoring-usage).

The summary is read-only and standard library only. CSV output prefixes a cell that would start
a spreadsheet formula (`=`, `+`, `-`, `@`, tab, carriage return) with `'`; text output escapes
control characters even when the file was edited by hand.

`--record-stop <agent-id>` is the one write: the Lead runs it after it stops a subagent itself
(`agent-delivery` Section 9), from its checkout on the sprint branch, and it appends a
`lead_stop` record through `session_records.record_lead_stop`, which names the checkout it was
written from (`writer`; not a verified identity). It refuses an agent id other than letters,
digits, `_`, and `-`, and a `--role` other than the template's subagent roles. Like every
record it is best effort: it exits 0 whether or not the record was written, and writes nothing
when `agent_records` is false in `.agents/config.json`.

Usage:
  python3 scripts/agent_records.py [--sprint N] [--since YYYY-MM-DD] [--top N]
                                   [--format text|json|csv] [--file PATH] [--tasks DIR]
                                   [--verdicts PATH] [--config PATH] [--launches PATH]
  python3 scripts/agent_records.py --record-stop AGENT_ID [--role ROLE] [--reason TEXT]
`--tasks` names the directory of the Lead's task files; the default is the main checkout's
`docs/tasks` when `--file` is not given, else none. `--verdicts` names the verdict record; the
default is the main checkout's `.git/agents/verdicts.jsonl` when `--file` is not given, else
none (no route then counts as escaped). `--config` names the config whose `model_routing.models`
is the map, and `--launches` the launch record, whose directory holds each launch's status;
their defaults are the main checkout's `.agents/config.json` and `.git/agents/launches.jsonl`
when `--file` is not given, else none (no model is then mapped, and no launch listed).
Exit status: 0 on success (also when there are no records), 2 on a usage error.
"""
import argparse
import csv
import json
import re
import shlex
import statistics
import sys
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / ".agents" / "policy"))
import session_records  # noqa: E402

_SPRINT = re.compile(r"(?:^|/)(?:sprint-(\d+)(?:-|$)|ticket-(\d+)\.\d+(?:-|$))")
_WORKTREE_TICKET = re.compile(r"ticket-(\d+)\.\d+")
_TASK_SPRINT = re.compile(r"sprint-(\d+)\.md")
_SESSIONS_HEADING = re.compile(r"#+\s+Sessions\s*", re.IGNORECASE)
_AGENT_ID = re.compile(r"[A-Za-z0-9_-]+")
TASK_FILES = Path("docs") / "tasks"
_KINDS = ("session", "decision", "turn_warning", "lead_stop", "route", "deny_redo")
# The verdict record the policy hook keeps in the git common directory (policy.VERDICT_RECORD).
VERDICT_RECORD = Path("agents") / "verdicts.jsonl"
TIER_ORDER = ("fast", "balanced", "default", "frontier")
RISK_ORDER = ("none", "path", "line", "diff")
_ROUTE_TEXT = ("unit", "tier", "effort", "risk")
_ROUTE_OPTIONAL_TEXT = ("head",)
_ROUTE_COUNTS = ("issue", "pr", "sprint")
# The launch record of scripts/agent_launch.py in the git common directory
# (policy.LAUNCH_RECORD); each launch's status is `launches/<id>/status.json` next to it.
LAUNCH_RECORD = Path("agents") / "launches.jsonl"
LAUNCH_STATE = "launches"
_LAUNCH_ID = re.compile(r"[0-9a-f]{16}")
# The role that runs each unit the router routes (scripts/model_route.py, DEFAULT_UNITS).
UNIT_ROLES = {"implement": "implementer", "fix": "implementer", "rebase": "implementer",
              "review": "reviewer", "rereview": "reviewer", "integrate": "integrator",
              "verify": "verifier", "research": "researcher"}
_SEGMENT = re.compile(r"[a-z0-9]+")
# How long a route record waits for a session to match it by time. The Lead routes a unit
# right before it starts that unit's session (`agent-delivery` Section 8), so the two are
# minutes apart; an hour also covers a batch of tickets routed before the first dispatch
# and a dispatch held by a permission prompt. A route older than that before a session's
# first record was never followed by a session (the Lead ran the unit itself, routed it
# twice, or launched it), and must not decide a later session's tier. It only chooses the
# tier a time match shows: a time match is never flagged, because no key ties a route to
# its session (#1362).
ROUTE_WAIT_MINUTES = 60
MIN_DURATION_SAMPLES = 5
ROLE_DEFAULT_MINUTES = {
    "implementer": {"p50": 60.0, "p90": 120.0, "samples": 0, "default": True},
    "reviewer": {"p50": 25.0, "p90": 45.0, "samples": 0, "default": True},
    "integrator": {"p50": 35.0, "p90": 60.0, "samples": 0, "default": True},
    "verifier": {"p50": 15.0, "p90": 30.0, "samples": 0, "default": True},
}
_FALLBACK_MINUTES = {"p50": 45.0, "p90": 90.0, "samples": 0, "default": True}
# The subagent roles `--record-stop --role` accepts: the template's agent definitions.
STOP_ROLES = tuple(ROLE_DEFAULT_MINUTES)
# Tools whose first operand names what the command does (`git push`, `gh pr`).
_SUBCOMMAND_TOOLS = {"git", "gh", "docker", "kubectl", "npm", "pnpm", "yarn", "cargo", "go"}
# git and docker options that take a separate value before the subcommand.
_VALUE_OPTIONS = {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "-H", "--host",
                  "--context", "-f", "--file", "-R", "--repo"}
_ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_FORMULA_START = ("=", "+", "-", "@", "\t", "\r")
DISPLAY_LIMIT = 120


def sprint_of(branch):
    """The sprint number a sprint or ticket branch names, else None."""
    match = _SPRINT.search(branch or "")
    if not match:
        return None
    return int(match.group(1) or match.group(2))


def sprint_of_location(branch, worktree=None):
    """The sprint a branch or worktree path names, else None."""
    found = sprint_of(branch)
    if found is not None:
        return found
    for text in (worktree, branch):
        if not text:
            continue
        match = _WORKTREE_TICKET.search(text)
        if match:
            return int(match.group(1))
    return None


def command_word(command):
    """The program a command runs, with the subcommand of a known tool (`git push`)."""
    try:
        words = shlex.split(command)
    except ValueError:
        words = command.split()
    while words and _ASSIGNMENT.match(words[0]):
        words = words[1:]
    if not words:
        return ""
    program = words[0]
    if program not in _SUBCOMMAND_TOOLS:
        return program
    rest = iter(words[1:])
    for word in rest:
        if word in _VALUE_OPTIONS:
            next(rest, None)
        elif not word.startswith("-"):
            return f"{program} {word}"
    return program


def csv_cell(value):
    """`value` as a CSV cell that a spreadsheet does not read as a formula."""
    text = str(value)
    return "'" + text if text.startswith(_FORMULA_START) else text


def _time(text):
    try:
        moment = datetime.fromisoformat(text)
    except (TypeError, ValueError):
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def load(path):
    """(records, skipped): the well-formed records of the file, and the count of other lines."""
    records, skipped = [], 0
    with open(path, encoding="utf-8", errors="replace") as handle:
        for line in handle:
            if not line.strip():
                continue
            try:
                record = json.loads(line)
            except ValueError:
                skipped += 1
                continue
            if well_formed(record):
                records.append(record)
            else:
                skipped += 1
    return records, skipped


_TEXT_FIELDS = ("time", "runtime", "agent_type", "agent_id", "branch", "action", "reason",
                "command", "event", "outcome", "transcript", "worktree", "writer", "model")
_TEXT_LISTS = ("blocked_by", "models")
_COUNT_FIELDS = ("turn", "max_turns")


def _count_or_none(value):
    return value is None or (isinstance(value, int) and not isinstance(value, bool))


def well_formed(record):
    """Whether `record` is a session, decision, turn_warning, or lead_stop object whose fields
    have the types the summary reads: text or null, an integer or null for `turn` and
    `max_turns`, and a list of text for `blocked_by` and `models`; a turn_warning or
    lead_stop names its agent id. A record without `model` or `models` (written before
    #1173) is well formed."""
    if not isinstance(record, dict) or record.get("record") not in _KINDS:
        return False
    if any(not isinstance(record.get(name), (str, type(None))) for name in _TEXT_FIELDS):
        return False
    if not all(_count_or_none(record.get(name)) for name in _COUNT_FIELDS):
        return False
    if record["record"] in ("turn_warning", "lead_stop") and not record.get("agent_id"):
        return False
    if record["record"] == "route" and not _route_well_formed(record):
        return False
    return all(record.get(name) is None
               or (isinstance(record[name], list)
                   and all(isinstance(item, str) for item in record[name]))
               for name in _TEXT_LISTS)


def _route_well_formed(record):
    """Whether a route record has text unit, tier, effort, and risk, text or null head, an
    integer or null issue, pr, and sprint, a list of text risk_domains, and a bool
    extra_review."""
    if not all(isinstance(record.get(name), str) and record.get(name)
               for name in _ROUTE_TEXT):
        return False
    if any(not isinstance(record.get(name), (str, type(None)))
           for name in _ROUTE_OPTIONAL_TEXT):
        return False
    if not all(_count_or_none(record.get(name)) for name in _ROUTE_COUNTS):
        return False
    domains = record.get("risk_domains")
    return (isinstance(domains, list) and all(isinstance(name, str) for name in domains)
            and isinstance(record.get("extra_review"), bool))


def load_verdicts(path):
    """The verdict records (`verdict`, `head`, `time`) of the policy hook's verdict file;
    [] when there is none or it cannot be read. Other lines are skipped."""
    if not path:
        return []
    try:
        lines = Path(path).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    verdicts = []
    for line in lines:
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if (isinstance(entry, dict) and isinstance(entry.get("verdict"), str)
                and isinstance(entry.get("head"), str) and entry["head"]
                and isinstance(entry.get("time"), (str, type(None)))):
            verdicts.append({"verdict": entry["verdict"], "head": entry["head"],
                             "time": entry.get("time")})
    return verdicts


def route_sprint(record):
    """The sprint of a route record: its own `sprint`, else the sprint its branch names."""
    if record.get("sprint") is not None:
        return record["sprint"]
    return sprint_of(record.get("branch"))


def _same_head(one, other):
    """Whether two commit names are the same commit: either is a prefix of the other."""
    return bool(one) and bool(other) and (one.startswith(other) or other.startswith(one))


def _rank(order, name):
    return (order.index(name), name) if name in order else (len(order), name)


def route_escapes(records, verdicts, sprint=None, start=None):
    """Rows of the escape-rate table by tier and risk class (#1140), in tier then risk order.

    Each row: tier, risk, routes, followed (tied to a PR whose head a route record names),
    unjudged (tied to a PR no route record names a head for, so no verdict can be read
    against it, #1283), escaped (followed routes a later CHANGES verdict on their PR found
    wanting), findings (those later CHANGES verdicts), and rate (escaped over followed; None
    when none was followed). The head and issue-to-PR maps read every route record; `start`
    (a datetime) limits only the routes counted. The module docstring states what counts as
    an escape and what the report cannot see."""
    routes = [record for record in records if record["record"] == "route"]
    heads, issue_pr = defaultdict(set), {}
    for record in routes:
        if record.get("pr") is None:
            continue
        if record.get("head"):
            heads[record["pr"]].add(record["head"])
        if record.get("issue") is not None:
            issue_pr.setdefault(record["issue"], record["pr"])
    by_pr = defaultdict(list)
    for entry in sorted(verdicts, key=_at):
        pr = next((number for number, named in heads.items()
                   if any(_same_head(entry["head"], head) for head in named)), None)
        if pr is not None:
            by_pr[pr].append(entry)
    rows = defaultdict(lambda: {"routes": 0, "followed": 0, "unjudged": 0, "escaped": 0,
                                "findings": 0})
    for record in routes:
        if sprint is not None and route_sprint(record) != sprint:
            continue
        if start is not None and (_time(record.get("time")) or start) < start:
            continue
        row = rows[(record["tier"], record["risk"])]
        row["routes"] += 1
        pr = record.get("pr")
        if pr is None:
            pr = issue_pr.get(record.get("issue"))
        if pr is None:
            continue
        if not heads.get(pr):
            row["unjudged"] += 1
            continue
        row["followed"] += 1
        later = [entry for entry in by_pr.get(pr, []) if _at(entry) >= _at(record)]
        if record["unit"] in ("review", "rereview"):
            own = next((index for index, entry in enumerate(later)
                        if _same_head(entry["head"], record.get("head"))), None)
            if own is not None:
                del later[own]
        found = sum(1 for entry in later if entry["verdict"] == "CHANGES")
        row["findings"] += found
        row["escaped"] += 1 if found else 0
    ordered = sorted(rows, key=lambda key: (_rank(TIER_ORDER, key[0]), _rank(RISK_ORDER, key[1])))
    return [dict(rows[key], tier=key[0], risk=key[1],
                 rate=round(rows[key]["escaped"] / rows[key]["followed"], 2)
                 if rows[key]["followed"] else None)
            for key in ordered]


def _json_object(path):
    """The JSON object in the file at `path`; {} when there is none or it cannot be read."""
    try:
        found = json.loads(Path(path).read_text(encoding="utf-8", errors="replace"))
    except (TypeError, OSError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


def _name(value):
    """`value` when it is non-empty text, else None."""
    return value if isinstance(value, str) and value else None


def load_launches(path):
    """The launches of the launch record at `path` (scripts/agent_launch.py), in file order:
    each `id`, `role`, `pr`, `base`, `head` (`head_at_start`), `time`, `runtime`, `requested`
    (the record's `model`), and `reported` (`model_reported` of the launch's status,
    `launches/<id>/status.json` next to the record). A record written before #1173 has no
    runtime or model, and a launch without a status no reported model: each is None, and so
    is a reported `unknown`. `runtime` is the name the record holds, read as written: `grok` or
    `antigravity`, and `cursor` in a row written before #1389. [] when there is no
    record; a line that is no launch, or repeats an id, is skipped."""
    if not path:
        return []
    try:
        lines = Path(path).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    launches, seen = [], set()
    for line in lines:
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        ident = entry.get("id") if isinstance(entry, dict) else None
        if not isinstance(ident, str) or not _LAUNCH_ID.fullmatch(ident) or ident in seen:
            continue
        seen.add(ident)
        status = _json_object(Path(path).parent / LAUNCH_STATE / ident / "status.json")
        when = _name(entry.get("time"))
        launches.append({
            "id": ident, "role": _name(entry.get("role")) or "unknown",
            "pr": entry.get("pr") if _count_or_none(entry.get("pr")) else None,
            "base": _name(entry.get("base")), "head": _name(entry.get("head_at_start")),
            "time": when[:-1] + "+00:00" if when and when.endswith("Z") else when,
            "runtime": _name(entry.get("runtime")), "requested": _name(entry.get("model")),
            "reported": _reported_model(status.get("model_reported"))})
    return launches


def _reported_model(value):
    """A launch status's reported model, or None: the literal `unknown`, which a Grok stream's
    init line names when no model is known (#1389), is no model."""
    name = _name(value)
    return None if name is None or name.strip().lower() == "unknown" else name


def runtime_models(config, runtime):
    """{tier: model} of `runtime` in `model_routing.models` of `config`; {} when the block,
    the key, or the runtime's entry is missing or malformed. The router's reader
    (`model_route.runtime_models`) imports this script, so this is a reader of its own; a
    test compares the two."""
    block = config.get("model_routing") if isinstance(config, dict) else None
    models = block.get("models") if isinstance(block, dict) else None
    entry = models.get(runtime) if isinstance(models, dict) and runtime else None
    if not isinstance(entry, dict):
        return {}
    return {tier: model.strip() for tier, model in entry.items()
            if tier in TIER_ORDER and isinstance(model, str) and model.strip()}


def model_matches(mapped, recorded):
    """Whether the `recorded` model is the `mapped` one: ignoring case, the mapped name's
    segments (runs of letters and digits) are a run of whole segments of the recorded id,
    so the alias `opus` and the prefix `claude-opus-5` both match `claude-opus-5-5`. False
    when either names nothing."""
    wanted = _SEGMENT.findall((mapped or "").lower()) if isinstance(mapped, str) else []
    got = _SEGMENT.findall((recorded or "").lower()) if isinstance(recorded, str) else []
    if not wanted or not got:
        return False
    return any(got[index:index + len(wanted)] == wanted
               for index in range(len(got) - len(wanted) + 1))


def _routes_by_role(records):
    """{role: [(time, 0, file index, route record)]} of the routes whose unit a role runs."""
    by_role = defaultdict(list)
    for index, record in enumerate(records):
        role = UNIT_ROLES.get(record.get("unit")) if record["record"] == "route" else None
        if role:
            by_role[role].append((_at(record), 0, index, record))
    return by_role


def routed_tiers(sessions, by_role):
    """{agent id: (tier, how, why)}: the tier each session was routed to, how it was matched
    ("head" or "time"), or None, None and why not. The module docstring states the rule. A
    time match is a best guess that `_model_row` never flags: the records hold no key
    shared by a route and its session (#1362)."""
    found, waiting, taken = {}, defaultdict(list), set()
    window = timedelta(minutes=ROUTE_WAIT_MINUTES)
    for agent, entry in sessions.items():
        if not entry["events"]:
            found[agent] = (None, None, "no start or stop record")
            continue
        first = min(entry["events"], key=_at)
        heads = [stop["head"] for stop in entry["stops"] if stop.get("head")]
        # Only a route at or before the session's first start can be its own: a later one
        # for the same head is another review's (as `launch_tier` bounds its routes).
        named = [item for item in by_role.get(entry["role"], [])
                 if item[0] <= _at(first)
                 and any(_same_head(item[3].get("head"), head) for head in heads)]
        if named:
            route = max(named)
            found[agent] = (route[3]["tier"], "head", None)
            taken.add(route[2])
        elif _time(first.get("time")) is None:
            found[agent] = (None, None, "its first record has no readable time")
        else:
            waiting[entry["role"]].append((_at(first), 1, first.get("_order", 0), agent))
    for role, starts in waiting.items():
        # A route without a readable time matches nothing by time.
        routes = [item for item in by_role.get(role, [])
                  if item[2] not in taken and _time(item[3].get("time")) is not None]
        # `left` holds the times of the routes that still wait, `batch` the routes recorded
        # since none waited: which of them an earlier session took is unknown. `took` says
        # that a session has taken a route of this batch.
        batch, left, took = [], [], False
        # A route in the same second as a start was recorded first: the Lead routes, then
        # starts the session.
        for when, kind, _, item in sorted(routes + starts, key=lambda each: each[:3]):
            if kind == 0:
                if not left:
                    batch, took = [], False
                batch.append((when, item["tier"]))
                left.append(when)
                continue
            left = [at for at in left if when - at <= window]
            if not left:
                batch, took = [], False
            elif not took:
                # No session took a route of this batch, so one that waited longer than
                # the window is an orphan and leaves it. Once a session has taken one,
                # the route it took may be the old one: every tier of the batch stays.
                batch = [each for each in batch if when - each[0] <= window]
            if not left:
                found[item] = (None, None, "no route record of its role waits in the "
                                           f"{ROUTE_WAIT_MINUTES} minutes before its start")
                continue
            left.pop(0)
            took = True
            tiers = {tier for _, tier in batch}
            found[item] = ((tiers.pop(), "time", None) if len(tiers) == 1 else
                           (None, None, "the routes before its start name more than one tier"))
    return found


def launch_tier(launch, by_role):
    """(tier, how, why) of a launch: the latest route of its role's units for its PR at or
    before it, on its head when the route names one ("head"), else by the PR alone ("pr")."""
    when = _time(launch["time"])
    named = [item for item in by_role.get(launch["role"], [])
             if launch["pr"] is not None and item[3].get("pr") == launch["pr"]
             and (when is None or item[0] <= when)
             and (not item[3].get("head") or not launch["head"]
                  or _same_head(item[3]["head"], launch["head"]))]
    if not named:
        return None, None, "no route record names its pull request before it"
    route = max(named)[3]
    return route["tier"], "head" if route.get("head") and launch["head"] else "pr", None


def _model_row(kind, ident, role, runtime, recorded, routed, config, running=False, **extra):
    """One row of the model report: who ran, on what, and what its routed tier maps to.

    `match` is the kind of match: "head" (a session whose stop head a route names),
    "launch" (a launch matched by its pull request), "time" (a session matched only by
    time), or None with no route. Only a head or launch match can be a `mismatch`. A time
    match is a best guess, since no record ties a route to its session (#1362): a differing
    model there is `time_differs`, never a mismatch. `running` is an open session."""
    tier, how, why = routed
    expected = runtime_models(config, runtime).get(tier) if tier else None
    differs = bool(expected) and any(not model_matches(expected, model) for model in recorded)
    silent = bool(expected) and not recorded
    return dict(extra, kind=kind, id=ident, role=role, runtime=runtime, models=recorded,
                tier=tier, how=how, why=why, expected=expected,
                match="launch" if kind == "launch" and how else how,
                # A routed tier with a mapped model and no model recorded: no proof of what
                # ran. No recorded model is not a differing one, so it is no mismatch. A
                # session that has not stopped has recorded none yet.
                unrecorded=silent and not running, running=silent and running,
                mismatch=differs and how != "time",
                time_differs=differs and how == "time")


def session_models(sessions, every_session, records, launches, config, keep, sprint=None,
                   start=None):
    """The rows of the model report (#1173): one per session of `sessions` that `keep`
    (agent id) accepts, by first record, then one per launch of `sprint` from `start` on.
    `records` are all the records and `every_session` the sessions joined from them: the
    routes are matched over those, so no filter moves a route to another session."""
    by_role = _routes_by_role(records)
    tiers = routed_tiers(every_session, by_role)
    rows = []
    for agent, entry in sessions.items():
        if not keep(agent) or not (entry["events"] or entry["warnings"]):
            continue
        seen = sorted(entry["events"] + entry["warnings"], key=_at)
        recorded = []
        for stop in sorted(entry["stops"], key=_at):
            for model in stop.get("models") or [stop.get("model")]:
                if model and model not in recorded:
                    recorded.append(model)
        runtime = next((r["runtime"] for r in seen if r.get("runtime")), None)
        rows.append((_at(seen[0]), agent, _model_row(
            "session", agent, entry["role"], runtime, recorded, tiers[agent], config,
            running=_is_open(entry), requested=None, reported=None)))
    rows = [row for _, _, row in sorted(rows, key=lambda each: each[:2])]
    for launch in launches or []:
        if sprint is not None and sprint_of(launch["base"]) != sprint:
            continue
        if start is not None and (_time(launch["time"]) or start) < start:
            continue
        recorded = []
        for model in (launch["requested"], launch["reported"]):
            if model and model not in recorded:
                recorded.append(model)
        rows.append(_model_row("launch", launch["id"], launch["role"], launch["runtime"],
                               recorded, launch_tier(launch, by_role), config,
                               requested=launch["requested"], reported=launch["reported"]))
    return rows


def sessions_table_sprints(tasks_dir):
    """{agent id: sprint} from the `## Sessions` tables of the `sprint-<N>.md` task files in
    `tasks_dir` (the Lead's, `agent-delivery` Section 9); {} when there are none.

    A row's agent id is its `Agent id` column (by the header's name, a leading `agent-`
    dropped); the sprint is the task file's number. The first file that names an id wins."""
    found = {}
    if not tasks_dir or not Path(tasks_dir).is_dir():
        return found
    for task in sorted(Path(tasks_dir).glob("sprint-*.md")):
        match = _TASK_SPRINT.fullmatch(task.name)
        if not match:
            continue
        try:
            lines = task.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        in_table, column = False, None
        for line in lines:
            if line.startswith("#"):
                in_table, column = bool(_SESSIONS_HEADING.fullmatch(line.strip())), None
                continue
            if not in_table or not line.lstrip().startswith("|"):
                continue
            cells = [cell.strip().strip("`").strip()
                     for cell in line.strip().strip("|").split("|")]
            if column is None:
                column = next((index for index, name in enumerate(cells)
                               if name.lower().startswith("agent")), -1)
                continue
            if column < 0 or column >= len(cells) or all(set(c) <= set(":-") for c in cells):
                continue
            agent = cells[column].removeprefix("agent-")
            if _AGENT_ID.fullmatch(agent):
                found.setdefault(agent, int(match.group(1)))
    return found


def _role(record):
    return record.get("agent_type") or "main"


_EPOCH = datetime.min.replace(tzinfo=timezone.utc)


def _at(record):
    return _time(record.get("time")) or _EPOCH


def _last_event(entry):
    """The session's latest start or stop record by time (file order breaks a tie), or None."""
    events = sorted(entry["events"], key=_at)
    return events[-1] if events else None


def _after(later, earlier):
    """Whether `later` happened after `earlier`.

    Equal timestamps are not enough: a resume and a Lead stop often share a second, and the
    file order is the order they were written (#1037)."""
    if _at(later) != _at(earlier):
        return _at(later) > _at(earlier)
    return later.get("_order", 0) > earlier.get("_order", 0)


def _lead_stopped(entry, last):
    """Whether a `lead_stop` is after `last`, the session's latest start or stop.

    With no start or stop, any lead_stop ended it. The same second counts only when the
    lead_stop is later in the file than `last` (#1037)."""
    if last is None:
        return bool(entry["lead_stops"])
    return any(_after(lead, last) for lead in entry["lead_stops"])


def _is_open(entry):
    """Whether the session may still be running or have run to its turn cap (#936): its
    latest start or stop is a start, or a stop the stop gate or process guard blocked, and no
    `lead_stop` record is after it. No stop hook fires at the turn cap, so a resumed
    session that ran to it, or one that ran on after a blocked stop, ends on such a record.
    Turn warnings with no start or stop are open too: the session was seen and has not
    ended (#1037)."""
    last = _last_event(entry)
    if _lead_stopped(entry, last):
        return False
    if last is None:
        return bool(entry["warnings"])
    return last.get("event") != "stop" or last.get("outcome") == "blocked"


def _outcome(entry):
    """The last outcome of a session: `lead_stopped` when a Lead's stop record is at or after
    its latest start or stop, else `open` when `_is_open`, else its last stop's outcome."""
    last = _last_event(entry)
    if _lead_stopped(entry, last):
        return "lead_stopped"
    if _is_open(entry):
        return "open"
    return last.get("outcome") or "unknown"


def _end(entry, last):
    """When `last` (a stop) really ended: the Lead's stop if it closed a blocked one."""
    ended = _time(last.get("time"))
    if last.get("outcome") != "blocked" or not _lead_stopped(entry, last):
        return ended
    closing = [lead for lead in entry["lead_stops"] if _after(lead, last)]
    if not closing:
        return ended
    lead = max(closing, key=lambda item: (_at(item), item.get("_order", 0)))
    return _time(lead.get("time")) or ended


def _minutes(entry):
    """Minutes from the session's first start to its final stop; None while it is open or
    when either time is missing. A blocked stop the Lead later closed is timed to that
    `lead_stop`, which is when the session really ended (#1037)."""
    last = _last_event(entry)
    if not entry["starts"] or last is None or last.get("event") != "stop" or _is_open(entry):
        return None
    began, ended = _time(min(entry["starts"], key=_at).get("time")), _end(entry, last)
    if began and ended and ended >= began:
        return (ended - began).total_seconds() / 60
    return None


def _warning_text(record):
    turn, budget = record.get("turn"), record.get("max_turns")
    if turn is None:
        return None
    return f"turn {turn} of {budget}" if budget is not None else f"turn {turn}"


def _join_sessions(records):
    """{agent id: session} of `records`: each agent's role, starts, stops, turn warnings,
    and lead stops, and its `events` (starts and stops). A record with no agent id and a
    decision join no session."""
    sessions = defaultdict(lambda: {"role": None, "starts": [], "stops": [], "warnings": [],
                                    "lead_stops": [], "events": []})
    # File order breaks a tie when two records share a second (#1037). Copies, so the
    # caller's records stay unchanged.
    for order, record in enumerate(records):
        agent, kind = record.get("agent_id"), record["record"]
        if not agent or kind in ("decision", "deny_redo"):
            continue
        record = dict(record, _order=order)
        entry = sessions[agent]
        if kind == "lead_stop":
            entry["lead_stops"].append(record)
            continue
        entry["role"] = entry["role"] or _role(record)
        if kind == "turn_warning":
            entry["warnings"].append(record)
        else:
            entry["stops" if record.get("event") == "stop" else "starts"].append(record)
            entry["events"].append(record)
    for entry in sessions.values():
        named = next((r["agent_type"] for r in entry["lead_stops"] if r.get("agent_type")), None)
        entry["role"] = entry["role"] or named or "unknown"
    return sessions


def summarise(records, sprint=None, since=None, top=10, table=None, verdicts=None,
              config=None, launches=None):
    """The summary of `records` for `sprint` (an int) and from `since` (YYYY-MM-DD); `table`
    is {agent id: sprint} from the Lead's Sessions tables (`sessions_table_sprints`), and
    `verdicts` the reviewer verdict records (`load_verdicts`) the route escapes are read
    against. `config` is the config whose `model_routing.models` maps each tier's model, and
    `launches` the launched roles (`load_launches`), for the model report (#1173)."""
    every_record, start = records, None
    if since is not None:
        start = datetime.fromisoformat(since).replace(tzinfo=timezone.utc)
        records = [r for r in records if (_time(r.get("time")) or start) >= start]

    decided = {}
    unidentified = defaultdict(lambda: {"starts": 0, "stops": 0})
    for record in records:
        agent, kind = record.get("agent_id"), record["record"]
        if not agent:
            # A subagent's start or stop with no agent id (#1221) is counted for its role
            # and joined to nothing: two such subagents are never one session.
            if kind == "session" and record.get("agent_type") and sprint in (
                    None, sprint_of_location(record.get("branch"), record.get("worktree"))):
                event = "stops" if record.get("event") == "stop" else "starts"
                unidentified[record["agent_type"]][event] += 1
        elif kind == "decision":
            found = sprint_of(record.get("branch"))
            if found is not None:
                decided.setdefault(agent, found)
    sessions = _join_sessions(records)
    # A route is matched over the sessions of every record: a filter chooses the rows that
    # are shown, never the session a route belongs to (#1173).
    every_session = sessions if since is None else _join_sessions(every_record)

    def session_sprint(agent, entry):
        for record in entry["stops"] + entry["starts"] + entry["warnings"]:
            found = sprint_of_location(record.get("branch"), record.get("worktree"))
            if found is not None:
                return found
        # The Sessions table outranks a lead_stop: a stop the Lead records late, from the next
        # sprint's branch, would otherwise move the session to that sprint.
        found = (table or {}).get(agent)
        if found is not None:
            return found
        for record in entry["lead_stops"]:
            found = sprint_of(record.get("branch"))
            if found is not None:
                return found
        return decided.get(agent)

    sprints = {agent: session_sprint(agent, entry) for agent, entry in sessions.items()}

    roles = defaultdict(lambda: {"sessions": 0, "outcomes": Counter(), "blocked_stops": Counter(),
                                 "durations": []})
    open_sessions, lead_stops, warnings = [], [], Counter()
    for agent, entry in sessions.items():
        if sprint is not None and sprints[agent] != sprint:
            continue
        warnings[entry["role"]] += len(entry["warnings"])
        for stop in entry["lead_stops"]:
            lead_stops.append({"agent_id": agent, "role": entry["role"],
                               "time": stop.get("time"), "reason": stop.get("reason"),
                               "writer": stop.get("writer")})
        if _is_open(entry):
            if entry["events"]:
                started = min(entry["events"], key=_at).get("time")
            else:
                started = None
            open_sessions.append({
                "agent_id": agent, "role": entry["role"],
                "started": started,
                "turn_warnings": len(entry["warnings"]),
                "last_warning": _warning_text(entry["warnings"][-1]) if entry["warnings"] else None})
        # A lead_stop with no session and no warning is listed above and is not a session.
        # Turn warnings with no start still are (#1037).
        if not entry["events"] and not entry["warnings"]:
            continue
        role = roles[entry["role"]]
        role["sessions"] += 1
        role["outcomes"][_outcome(entry)] += 1
        for stop in entry["stops"]:
            role["blocked_stops"].update(stop.get("blocked_by") or [])
        took = _minutes(entry)
        if took is not None:
            role["durations"].append(took)

    actions, by_command, by_reason, by_role, commands, asks = (Counter() for _ in range(6))
    for record in records:
        if record["record"] != "decision":
            continue
        own = sprint_of(record.get("branch"))
        if own is None:
            own = sprints.get(record.get("agent_id"))
        if sprint is not None and own != sprint:
            continue
        action, command = record.get("action"), record.get("command") or ""
        actions[action] += 1
        if action == "ask":
            asks[command_word(command)] += 1
        elif action == "deny":
            by_command[command_word(command)] += 1
            by_reason[record.get("reason") or ""] += 1
            by_role[_role(record)] += 1
            commands[command] += 1

    # A deny_redo record (#1238) counts for its role in the sprint its branch names, else in
    # its session's sprint, as a decision does.
    redos = Counter()
    for record in records:
        if record["record"] != "deny_redo":
            continue
        own = sprint_of(record.get("branch"))
        if own is None:
            own = sprints.get(record.get("agent_id"))
        if sprint is None or own == sprint:
            redos[_role(record)] += 1

    def minutes(values):
        if not values:
            return {"timed": 0}
        return {"timed": len(values), "median": round(statistics.median(values), 1),
                "max": round(max(values), 1)}

    models = session_models(sessions, every_session, every_record, launches, config,
                            lambda agent: sprint is None or sprints[agent] == sprint,
                            sprint, start)
    mismatches = Counter(row["role"] for row in models if row["mismatch"])
    unrecorded = Counter(row["role"] for row in models if row["unrecorded"])
    by_time = Counter(row["role"] for row in models if row["time_differs"])

    return {
        "session_models": models,
        "model_mismatches": dict(sorted(mismatches.items())),
        "model_time_differences": dict(sorted(by_time.items())),
        "model_unrecorded": dict(sorted(unrecorded.items())),
        "unidentified": {role: dict(counts) for role, counts in sorted(unidentified.items())},
        "filter": {"sprint": sprint, "since": since},
        "sessions": {name: {"sessions": role["sessions"], "outcomes": dict(role["outcomes"]),
                            "blocked_stops": dict(role["blocked_stops"]),
                            "minutes": minutes(role["durations"])}
                     for name, role in sorted(roles.items())},
        "role_thresholds": role_duration_thresholds(_durations_by_role(sessions)),
        "open_sessions": sorted(open_sessions, key=lambda e: (e["started"] or "", e["agent_id"])),
        "turn_warnings": {name: count for name, count in sorted(warnings.items()) if count},
        "lead_stops": sorted(lead_stops, key=lambda e: (e["time"] or "", e["agent_id"])),
        "decisions": dict(actions),
        "denials_by_command": dict(by_command.most_common()),
        "denials_by_reason": dict(by_reason.most_common()),
        "denials_by_role": dict(by_role.most_common()),
        "top_denied_commands": [[command, count] for command, count in commands.most_common(top)],
        "asks_by_command": dict(asks.most_common()),
        "deny_redos": dict(sorted(redos.items())),
        "route_escapes": route_escapes(every_record, verdicts or [], sprint, start),
    }


def _durations_by_role(sessions):
    """Minutes from first start to final stop (`_minutes`), per role, for every agent session
    that is not open."""
    by_role = defaultdict(list)
    for entry in sessions.values():
        took = _minutes(entry)
        if took is not None:
            by_role[entry["role"] or "main"].append(took)
    return by_role


def _percentile(values, percent):
    ordered = sorted(values)
    if percent == 50:
        return statistics.median(ordered)
    if len(ordered) == 1:
        return ordered[0]
    return statistics.quantiles(ordered, n=100, method="inclusive")[percent - 1]


def role_duration_thresholds(by_role):
    """Per-role p50 and p90 minutes; defaults when fewer than MIN_DURATION_SAMPLES exist."""
    thresholds = {}
    for role in sorted(by_role):
        values = by_role[role]
        if len(values) >= MIN_DURATION_SAMPLES:
            thresholds[role] = {
                "samples": len(values),
                "p50": round(_percentile(values, 50), 1),
                "p90": round(_percentile(values, 90), 1),
                "default": False,
            }
            continue
        base = ROLE_DEFAULT_MINUTES.get(role, _FALLBACK_MINUTES)
        thresholds[role] = {
            "samples": len(values),
            "p50": base["p50"],
            "p90": base["p90"],
            "default": True,
        }
    return thresholds


def _show(value):
    return session_records.bounded(value, DISPLAY_LIMIT)


def render_text(summary, path, skipped):
    flt = summary["filter"]
    scope = " ".join(filter(None, (f"Sprint {flt['sprint']}" if flt["sprint"] is not None else "",
                                   f"since {flt['since']}" if flt["since"] else ""))) or "All records"
    lines = [f"{scope} ({path})"]
    if skipped:
        lines.append(f"{skipped} line(s) skipped: not a record")
    lines.append("")
    lines.append("Sessions per role:")
    if not summary["sessions"]:
        lines.append("  none")
    for name, role in summary["sessions"].items():
        outcomes = ", ".join(f"{k} {v}" for k, v in sorted(role["outcomes"].items()))
        blocked = ", ".join(f"{k} {v}" for k, v in sorted(role["blocked_stops"].items())) or "none"
        timing = role["minutes"]
        took = (f"median {timing['median']} min, max {timing['max']} min over {timing['timed']}"
                if timing["timed"] else "no start and stop pair")
        lines.append(f"  {_show(name)}: {role['sessions']} session(s); last outcome: {outcomes}; "
                     f"blocked stops: {blocked}; {took}")
    lines += ["", "Open sessions: no final stop after the last start, or a blocked last stop "
                  "(each possibly stopped at its turn cap, or still running):"]
    if not summary["open_sessions"]:
        lines.append("  none")
    for entry in summary["open_sessions"]:
        warned = (f"{entry['turn_warnings']} turn warning(s), last at {entry['last_warning']}"
                  if entry["turn_warnings"] else "no turn warning")
        when = _show(entry["started"]) if entry["started"] else "no start record"
        lines.append(f"  {_show(entry['agent_id'])} ({_show(entry['role'])}), started "
                     f"{when}; {_show(warned)}")
    lines += ["", "Turn warnings per role:"]
    if not summary["turn_warnings"]:
        lines.append("  none")
    lines += [f"  {_show(name)}: {count}" for name, count in summary["turn_warnings"].items()]
    lines += ["", "Sessions the Lead stopped:"]
    if not summary["lead_stops"]:
        lines.append("  none")
    for entry in summary["lead_stops"]:
        reason = f": {_show(entry['reason'])}" if entry["reason"] else ""
        lines.append(f"  {_show(entry['agent_id'])} ({_show(entry['role'])}) at "
                     f"{_show(entry['time'])}, written from "
                     f"{_show(entry.get('writer') or 'unknown')}{reason}")
    thresholds = summary.get("role_thresholds") or {}
    lines += ["", "Role duration thresholds (minutes; stalled past p90):"]
    if not thresholds:
        lines.append("  none")
    for name, stats in thresholds.items():
        source = (f"default, {stats['samples']} timed session(s)"
                  if stats["default"] else f"{stats['samples']} timed session(s)")
        lines.append(f"  {_show(name)}: p50 {stats['p50']}, p90 {stats['p90']} ({source})")
    decisions = summary["decisions"]
    lines += ["", f"Policy decisions: {decisions.get('deny', 0)} deny, {decisions.get('ask', 0)} ask"]
    sections = (("Denials per command word", summary["denials_by_command"].items()),
                ("Denials per reason", summary["denials_by_reason"].items()),
                ("Denials per role", summary["denials_by_role"].items()),
                ("Most denied commands", summary["top_denied_commands"]),
                ("Asks per command word", summary["asks_by_command"].items()))
    for title, items in sections:
        items = list(items)
        if items:
            lines.append(f"{title}:")
            lines += [f"  {count:>4}  {_show(key)}" for key, count in items]
    lines += ["", "Route escapes by tier and risk class (a later CHANGES verdict on the "
                  "route's PR; escaped over followed):"]
    escapes = summary.get("route_escapes") or []
    if not escapes:
        lines.append("  none")
    for row in escapes:
        rate = (f"{100 * row['escaped'] / row['followed']:.0f}%" if row["followed"]
                else "n/a")
        lines.append(f"  {_show(row['tier'])} / {_show(row['risk'])}: {row['routes']} "
                     f"route(s), {row['followed']} followed to a PR, {row['escaped']} escaped "
                     f"({rate}), {row['findings']} later CHANGES"
                     + (f", {row['unjudged']} unjudged" if row.get("unjudged") else ""))
    lines += ["", "Models per session and launch (the model recorded against the one "
                  "model_routing.models maps for the routed tier):"]
    models = summary.get("session_models") or []
    if not models:
        lines.append("  none")
    for row in models:
        if row["kind"] == "launch":
            ran = (f"launch {_show(row['id'])} ({_show(row['role'])}, "
                   f"{_show(row['runtime'] or 'unknown runtime')}): requested "
                   f"{_show(row['requested'] or 'none')}, reported "
                   f"{_show(row['reported'] or 'unknown')}")
        else:
            ran = (f"{_show(row['id'])} ({_show(row['role'])}, "
                   f"{_show(row['runtime'] or 'unknown runtime')}): ran on "
                   f"{_show(', '.join(row['models']) or 'unknown')}")
        if row["tier"] is None:
            routed = f"routed tier unknown ({row['why']})"
        else:
            routed = (f"routed {_show(row['tier'])} (matched by {row['how']}), "
                      + (f"mapped to {_show(row['expected'])}" if row["expected"]
                         else "mapped model unknown")
                      + (" -- MISMATCH" if row["mismatch"] else "")
                      + (" -- differs from the tier matched by time"
                         if row.get("time_differs") else "")
                      + (" -- still running" if row.get("running") else "")
                      + (" -- model not recorded" if row.get("unrecorded") else ""))
        lines.append(f"  {ran}; {routed}")
    for title, key in (("Roles with a model mismatch", "model_mismatches"),
                       ("Roles whose model differs from the tier matched by time (a best "
                        "guess, never a mismatch)", "model_time_differences"),
                       ("Roles with a routed tier and no recorded model", "model_unrecorded")):
        counted = ", ".join(f"{_show(role)} {count}"
                            for role, count in (summary.get(key) or {}).items())
        lines.append(f"{title}: {counted or 'none'}")
    unidentified = summary.get("unidentified") or {}
    if unidentified:
        lines += ["", "Session records without an agent id (counted per role, never joined "
                      "into a session):"]
        lines += [f"  {_show(role)}: {counts['starts']} start(s), {counts['stops']} stop(s)"
                  for role, counts in unidentified.items()]
    # Added after the existing sections, which stay as they were (#1238).
    lines += ["", "Deny redos per role:"]
    redos = summary.get("deny_redos") or {}
    if not redos:
        lines.append("  none")
    lines += [f"  {_show(name)}: {count}" for name, count in redos.items()]
    return "\n".join(lines) + "\n"


def csv_rows(summary):
    yield ["section", "key", "value"]
    for name, role in summary["sessions"].items():
        yield ["sessions", name, role["sessions"]]
        for outcome, count in sorted(role["outcomes"].items()):
            yield ["outcome", f"{name} {outcome}", count]
        for check, count in sorted(role["blocked_stops"].items()):
            yield ["blocked_stops", f"{name} {check}", count]
        for stat in ("median", "max"):
            if stat in role["minutes"]:
                yield ["minutes", f"{name} {stat}", role["minutes"][stat]]
    for name, stats in summary.get("role_thresholds", {}).items():
        for stat in ("p50", "p90"):
            yield ["role_thresholds", f"{name} {stat}", stats[stat]]
        yield ["role_thresholds", f"{name} default", int(stats["default"])]
    for entry in summary.get("open_sessions", []):
        yield ["open_sessions", entry["agent_id"], entry["role"]]
    for name, count in summary.get("turn_warnings", {}).items():
        yield ["turn_warnings", name, count]
    for entry in summary.get("lead_stops", []):
        yield ["lead_stops", entry["agent_id"], entry["role"]]
    for action, count in summary["decisions"].items():
        yield ["decisions", action, count]
    for section in ("denials_by_command", "denials_by_reason", "denials_by_role",
                    "asks_by_command"):
        for key, count in summary[section].items():
            yield [section, key, count]
    for command, count in summary["top_denied_commands"]:
        yield ["top_denied_commands", command, count]
    for role, count in summary.get("deny_redos", {}).items():
        yield ["deny_redos", role, count]
    for row in summary.get("route_escapes", []):
        for stat in ("routes", "followed", "unjudged", "escaped", "findings"):
            yield ["route_escapes", f"{row['tier']} {row['risk']} {stat}", row[stat]]
    for row in summary.get("session_models", []):
        key = f"launch {row['id']}" if row["kind"] == "launch" else row["id"]
        yield ["session_models", key, "; ".join(row["models"]) or "unknown"]
    for role, count in summary.get("model_mismatches", {}).items():
        yield ["model_mismatch", role, count]
    for role, count in summary.get("model_time_differences", {}).items():
        yield ["model_differs_by_time", role, count]
    for role, count in summary.get("model_unrecorded", {}).items():
        yield ["model_not_recorded", role, count]
    for role, counts in summary.get("unidentified", {}).items():
        for event in ("starts", "stops"):
            yield ["unidentified_sessions", f"{role} {event}", counts[event]]


def default_file(start):
    return session_records.records_file(start)


def _date(text):
    try:
        datetime.strptime(text, "%Y-%m-%d")
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a date (YYYY-MM-DD): {text!r}") from None
    return text


def _config(start):
    """The main checkout's `.agents/config.json` as a dict; {} when it cannot be read."""
    main_path = session_records.main_checkout(start)
    try:
        config = json.loads((main_path / ".agents" / "config.json").read_text(encoding="utf-8"))
    except (TypeError, OSError, ValueError):
        return {}
    return config if isinstance(config, dict) else {}


def record_stop(agent_id, role=None, reason=None, start=None):
    """Append the Lead's stop of `agent_id` and say whether it was written; always 0.

    An agent id outside `_AGENT_ID` or a role outside STOP_ROLES is refused unwritten, so the
    report keeps no junk; the command still exits 0, as every best-effort record does."""
    if not _AGENT_ID.fullmatch(agent_id or ""):
        print(f"Not recorded: {_show(agent_id)!r} is not an agent id (letters, digits, '_', "
              "'-').")
        return 0
    if role is not None and role not in STOP_ROLES:
        print(f"Not recorded: {_show(role)} is not a subagent role "
              f"({', '.join(STOP_ROLES)}).")
        return 0
    start = start or Path.cwd()
    written = session_records.record_lead_stop(start, _config(start), agent_id,
                                               agent_type=role, reason=reason)
    if written:
        print(f"Recorded the Lead's stop of {_show(agent_id)} in "
              f"{session_records.records_file(start)}.")
    else:
        print(f"Not recorded: the Lead's stop of {_show(agent_id)} (recording is off, or the "
              "records file cannot be written; records are best effort).")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--sprint", type=int, help="only records of this sprint number")
    parser.add_argument("--since", type=_date, help="only records from this date (YYYY-MM-DD, UTC)")
    parser.add_argument("--top", type=int, default=10, help="most denied commands shown (10)")
    parser.add_argument("--format", choices=("text", "json", "csv"), default="text")
    parser.add_argument("--file", type=Path, help="records file (default: the main checkout's)")
    parser.add_argument("--tasks", type=Path,
                        help="the Lead's task files (default: the main checkout's docs/tasks "
                             "when --file is not given)")
    parser.add_argument("--verdicts", type=Path,
                        help="the reviewer verdict record (default: the main checkout's "
                             ".git/agents/verdicts.jsonl when --file is not given)")
    parser.add_argument("--config", type=Path,
                        help="the config whose model_routing.models maps each tier's model "
                             "(default: the main checkout's .agents/config.json when --file "
                             "is not given). A session matched to its route by head, or a "
                             "launch matched by its pull request, is flagged when a model "
                             "it recorded differs from the mapped model of its routed "
                             "tier; a session matched only by time is never flagged: its "
                             "tier is a best guess, and a differing model is marked and "
                             "counted apart. Ignoring case, the mapped name must be the "
                             "recorded id or a run of whole segments of it (opus matches "
                             "claude-opus-5-5)")
    parser.add_argument("--launches", type=Path,
                        help="the launch record of scripts/agent_launch.py (default: the "
                             "main checkout's .git/agents/launches.jsonl when --file is not "
                             "given)")
    parser.add_argument("--record-stop", metavar="AGENT_ID",
                        help="record that the Lead stopped this subagent, then exit")
    parser.add_argument("--role", help="with --record-stop: the stopped subagent's role")
    parser.add_argument("--reason", help="with --record-stop: why it was stopped")
    args = parser.parse_args(argv)

    if args.record_stop is not None:
        return record_stop(args.record_stop, args.role, args.reason)
    if args.role is not None or args.reason is not None:
        parser.error("--role and --reason go with --record-stop")
    path = args.file or default_file(Path.cwd())
    if path is None or not path.is_file():
        print(f"No records at {path or 'this directory (not in a git checkout)'}.")
        return 0
    tasks, verdicts, config, launches = args.tasks, args.verdicts, args.config, args.launches
    if args.file is None:
        main_path = session_records.main_checkout(Path.cwd())
        if tasks is None:
            tasks = main_path / TASK_FILES if main_path else None
        if verdicts is None:
            verdicts = main_path / ".git" / VERDICT_RECORD if main_path else None
        if config is None:
            config = main_path / ".agents" / "config.json" if main_path else None
        if launches is None:
            launches = main_path / ".git" / LAUNCH_RECORD if main_path else None
    records, skipped = load(path)
    summary = summarise(records, sprint=args.sprint, since=args.since, top=args.top,
                        table=sessions_table_sprints(tasks), verdicts=load_verdicts(verdicts),
                        config=_json_object(config) if config else {},
                        launches=load_launches(launches))
    if args.format == "json":
        print(json.dumps(dict(summary, skipped_lines=skipped), indent=2, ensure_ascii=True))
    elif args.format == "csv":
        writer = csv.writer(sys.stdout, lineterminator="\n")
        for row in csv_rows(summary):
            writer.writerow([csv_cell(cell) for cell in row])
    else:
        sys.stdout.write(render_text(summary, path, skipped))
    return 0


if __name__ == "__main__":
    sys.exit(main())
