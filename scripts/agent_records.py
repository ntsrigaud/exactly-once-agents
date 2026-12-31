#!/usr/bin/env python3
"""Summarise the agent records (#584): sessions per role, outcomes, denials, tokens and turns.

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
- stated-form runs per role (#1656): the stop hook's `stated_form` records, the one run a
  stated-form deny allowed, counted as the deny redos are and apart from them;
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

A sprint is named by its key (#1713): its number and, for a lettered sprint, its one lowercase
letter (`15`, `15d`). The key is text, so `--sprint 15d` lists the records of
`feat/sprint-15d-...` and `<type>/ticket-15d.<M>-...` and `--sprint 15` lists none of them; a
route record written before #1713 holds an integer sprint and is read as its digits. When a
`--sprint` or `--since` selects no record, the text says `No record matched ...`, the JSON
holds `no_record_matched: true` (and `records_matched`, the count of records selected), and the
CSV a `no_record_matched` row: an empty list is then no record, not no denies.

A record belongs to a sprint by the branch it was written on (`feat/sprint-<N>-...`,
`<type>/ticket-<N>.<M>-...`) or by its worktree path. A session whose own records name no
sprint, such as one on the runtime's `worktree-agent-<id>` branch, belongs to the sprint of the
first of: the `work_branch` of its last stop that names one (#1879: the ticket, sprint, or
changelog branch the stop hook read in its checkout, from the branch checked out, then the one
remote-tracking ticket tip at HEAD, then the newest HEAD reflog checkout of such a branch, then
the one sprint or changelog tip; `session_records.py` documents the fields), a
row for its agent id in the `## Sessions` table of `docs/tasks/sprint-<N>.md`, a
`lead_stop` record for it (written on the Lead's sprint branch; the table comes first because
a stop recorded late from the next sprint's branch names that sprint), a decision its agent
made on a sprint or ticket branch. A deny written on no such branch belongs to the sprint of its agent's
session. What the work branch leaves unattributed: the main session, which writes no stop
record; a session ended at its turn cap, where no stop hook fires; a stop with neither fact;
a record written before #1879; and a `section_read` record of a subagent recorded without an
agent id, which joins no session.

Tokens and turns (#965). A subagent's stop record holds five fields, read from its transcript
at the stop (`session_records.transcript_usage`): `turns` (its assistant messages) and
`input_tokens`, `output_tokens`, `cache_creation_input_tokens` and `cache_read_input_tokens`
(the sums of each message's usage, each `message.id` counted once). The report shows them, for
one sprint or since a date, in text, JSON (`tokens`) and CSV (`tokens_session`, `tokens_role`,
`tokens_ticket`, `tokens_total`, `tokens_main_session`), after the sections above:
- per session, from its last stop that holds all five: each stop's sums cover the session up
  to that stop, so a session with several stops is counted once;
- per role, per ticket, and for the whole selection (the per-sprint total with `--sprint`).
  A session's ticket is the `<N>.<M>` its branch (`<type>/ticket-<N>.<M>-...`) or worktree
  path names, else the one its `work_branch` names (#1879), else the `no ticket` row: a
  session on a sprint or changelog branch, and a detached one whose stops name no work branch
  (a stop with neither fact, a failing git, a stop blocked before any git command, a stop
  written before #1879), names no ticket;
- each role, ticket and total line says over how many of its sessions the sums run and counts
  the others as `tokens not recorded`; a line with such a session is marked partial
  (`-- partial`, `partial` in JSON and CSV). A session of a runtime whose transcript holds no
  usage (any but Claude Code, `USAGE_RUNTIMES`) is named `this runtime writes no usage`
  (`runtime writes no usage` in JSON and CSV) and counted apart inside that number: nothing
  was left unread.
What is not counted: the main session (the Lead), which writes no stop record, so no total
holds its tokens, and the report says so; a session whose transcript was missing, unreadable
or over the cap (`session_records.TRANSCRIPT_USAGE_BYTES`, 64 MiB) at its stop; a stop written
before #965; and a session with no stop, such as one that ran to its turn cap. No
OpenTelemetry collector is needed: Claude Code can also export its own totals through one
(https://code.claude.com/docs/en/monitoring-usage), main session included.

Skill sections read (#1829). The turn-budget hook writes a `section_read` record for each
skill file a tool call read (`.agents/policy/turn_budget.py`; the fields are in
`session_records.py`). The report shows them last, for one sprint or since a date, in text,
JSON (`section_reads`) and CSV (`section_reads`, `section_unread`, `section_skill_files`):
- per role, the main session as the role `main` (a record with neither an agent id nor an
  agent type; a subagent recorded with an agent id and no type takes the role a `lead_stop`
  names for it, else `unknown`, here and in every role count, #1879), each skill file read with
  the number of
  sessions that read it, the number of reads, and the reads per way: `read` (the
  file-reading tool), `skill` (a skill load), and `command` (a shell command whose text
  names the path, which is no certain read). A file is a skill and a section number, so a
  read of the `.claude/skills/` mirror counts with the file it copies. A session is an agent
  id, or for the main session the runtime's session id, so reading a file again raises the
  reads and never the sessions;
- the skill files of the tree that no record of the selection names: every `SKILL.md` and
  `references/<N>-<slug>.md` under `--skills`, by default `.agents/skills` of this script's
  checkout. A file only a command named is not listed there: check its `command` count.
A read belongs to the sprint its branch names (the main session on the sprint branch), else
to its session's sprint, as a decision does. The records join no session and change no other
section. What the report cannot see is what the hook cannot: a file read through a pipe or
by a path a command does not spell, a tool the hook does not name, the skills a runtime
preloads without a tool call, and every read made while recording was off or the file full.
Comparing the reads with the sections each role is routed to is done by hand, against
`scripts/context_budget.py`.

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
                                   [--skills DIR]
  python3 scripts/agent_records.py --record-stop AGENT_ID [--role ROLE] [--reason TEXT]
`--tasks` names the directory of the Lead's task files; the default is the main checkout's
`docs/tasks` when `--file` is not given, else none. `--verdicts` names the verdict record; the
default is the main checkout's `.git/agents/verdicts.jsonl` when `--file` is not given, else
none (no route then counts as escaped). `--config` names the config whose `model_routing.models`
is the map, and `--launches` the launch record, whose directory holds each launch's status;
their defaults are the main checkout's `.agents/config.json` and `.git/agents/launches.jsonl`
when `--file` is not given, else none (no model is then mapped, and no launch listed).
Exit status: 0 on success (also when there are no records), 2 on a usage error (a `--sprint`
that is no sprint key, a `--since` that is no date).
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

# A sprint key (#1713): the sprint's number and, for a lettered sprint, its one lowercase
# letter (`15`, `15d`), as scripts/lib/branches.py reads a sprint branch. It is text, so
# sprint 15d is never sprint 15.
_KEY = r"\d+[a-z]?"
_SPRINT_KEY = re.compile(r"0*(\d+[a-z]?)", re.ASCII)
_SPRINT = re.compile(rf"(?:^|/)(?:sprint-({_KEY})(?:-|$)|ticket-({_KEY})\.\d+(?:-|$))",
                     re.ASCII)
_WORKTREE_TICKET = re.compile(rf"ticket-({_KEY})\.(\d+)", re.ASCII)
_BRANCH_TICKET = re.compile(rf"(?:^|/)ticket-({_KEY})\.(\d+)(?:-|$)", re.ASCII)
# The token report (#965). A stop record's `turns` and token sums, under these names
# (session_records.USAGE_FIELDS), and the runtimes whose transcript holds a usage to sum: a
# session of any other runtime has no tokens to record, which is not a transcript left unread.
USAGE_NAMES = ("turns", *session_records.USAGE_FIELDS)
USAGE_LABELS = ("turn(s)", "input", "output", "cache creation", "cache read")
USAGE_RUNTIMES = ("claude",)
NO_TICKET = "no ticket"
NOT_RECORDED = "tokens not recorded"
NO_USAGE_RUNTIME = "runtime writes no usage"
_TASK_SPRINT = re.compile(rf"sprint-({_KEY})\.md", re.ASCII)
_SESSIONS_HEADING = re.compile(r"#+\s+Sessions\s*", re.IGNORECASE)
_AGENT_ID = re.compile(r"[A-Za-z0-9_-]+")
TASK_FILES = Path("docs") / "tasks"
_KINDS = ("session", "decision", "turn_warning", "lead_stop", "route", "deny_redo",
          "stated_form", "section_read")
# The section reads (#1829): the skill tree whose files the report lists as unread, and the
# name of a reference section in it (`references/<N>-<slug>.md`).
SKILL_TREE = Path(".agents") / "skills"
_SECTION_FILE = re.compile(r"(\d+)-[A-Za-z0-9_-]+\.md", re.ASCII)
MAIN_ROLE = "main"
# The verdict record the policy hook keeps in the git common directory (policy.VERDICT_RECORD).
VERDICT_RECORD = Path("agents") / "verdicts.jsonl"
TIER_ORDER = ("fast", "balanced", "default", "frontier")
RISK_ORDER = ("none", "path", "line", "diff")
_ROUTE_TEXT = ("unit", "tier", "effort", "risk")
_ROUTE_OPTIONAL_TEXT = ("head",)
_ROUTE_COUNTS = ("issue", "pr")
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


def sprint_key(value):
    """The sprint key `value` names, as text (`15`, `15d`), else None: the digits of a
    sprint number without leading zeros, then at most one lowercase letter. An integer, as a
    route record written before #1713 holds, gives its digits."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return str(value) if value >= 0 else None
    match = _SPRINT_KEY.fullmatch(value) if isinstance(value, str) else None
    return match.group(1) if match else None


def sprint_of(branch):
    """The sprint key (text: `15`, `15d`) a sprint or ticket branch names, else None."""
    match = _SPRINT.search(branch or "")
    if not match:
        return None
    return sprint_key(match.group(1) or match.group(2))


def sprint_of_location(branch, worktree=None):
    """The sprint key a branch or worktree path names, else None."""
    found = sprint_of(branch)
    if found is not None:
        return found
    for text in (worktree, branch):
        if not text:
            continue
        match = _WORKTREE_TICKET.search(text)
        if match:
            return sprint_key(match.group(1))
    return None


def ticket_of(branch, worktree=None):
    """The ticket (`<N>.<M>`, as `103.1` or `15d.2`) a ticket branch names, else the one a
    worktree path or the branch names anywhere in it, else None."""
    match = _BRANCH_TICKET.search(branch or "")
    if not match:
        match = next(filter(None, (_WORKTREE_TICKET.search(text)
                                   for text in (worktree, branch) if text)), None)
    if not match:
        return None
    return f"{sprint_key(match.group(1))}.{match.group(2)}"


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
                "command", "event", "outcome", "transcript", "worktree", "writer", "model",
                "work_branch", "work_branch_from")
_TEXT_LISTS = ("blocked_by", "models")
_COUNT_FIELDS = ("turn", "max_turns", *USAGE_NAMES)
# The fields of a `section_read` record (#1829), read only on that kind.
_SECTION_TEXT = ("skill", "file", "how", "tree", "session")


def _count_or_none(value):
    return value is None or (isinstance(value, int) and not isinstance(value, bool))


def well_formed(record):
    """Whether `record` is a session, decision, turn_warning, or lead_stop object whose fields
    have the types the summary reads: text or null, an integer or null for `turn`,
    `max_turns`, and a stop's `turns` and token sums (USAGE_NAMES), and a list of text for
    `blocked_by` and `models`; a turn_warning or lead_stop names its agent id. A record
    without `model` or `models` (written before #1173), or without the token fields (before
    #965), is well formed. A section_read (#1829) names its skill, and holds text or null
    for its file, how, tree and session and an integer or null section."""
    if not isinstance(record, dict) or record.get("record") not in _KINDS:
        return False
    if any(not isinstance(record.get(name), (str, type(None))) for name in _TEXT_FIELDS):
        return False
    if not all(_count_or_none(record.get(name)) for name in _COUNT_FIELDS):
        return False
    if record["record"] == "section_read" and not (
            isinstance(record.get("skill"), str) and record["skill"]
            and all(isinstance(record.get(name), (str, type(None))) for name in _SECTION_TEXT)
            and _count_or_none(record.get("section"))):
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
    integer or null issue and pr, a null sprint or one `sprint_key` reads (text, or the
    integer of a record written before #1713), a list of text risk_domains, and a bool
    extra_review."""
    if not all(isinstance(record.get(name), str) and record.get(name)
               for name in _ROUTE_TEXT):
        return False
    if any(not isinstance(record.get(name), (str, type(None)))
           for name in _ROUTE_OPTIONAL_TEXT):
        return False
    if not all(_count_or_none(record.get(name)) for name in _ROUTE_COUNTS):
        return False
    if record.get("sprint") is not None and sprint_key(record["sprint"]) is None:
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
    """The sprint key of a route record: its own `sprint` (text, or the integer of a record
    written before #1713), else the sprint its branch names."""
    if record.get("sprint") is not None:
        return sprint_key(record["sprint"])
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
    """{agent id: sprint key} from the `## Sessions` tables of the `sprint-<N>.md` task files
    in `tasks_dir` (the Lead's, `agent-delivery` Section 9); {} when there are none.

    A row's agent id is its `Agent id` column (by the header's name, a leading `agent-`
    dropped); the sprint is the task file's key (`15`, `15d`). The first file that names an
    id wins."""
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
                found.setdefault(agent, sprint_key(match.group(1)))
    return found


def _role(record, sessions=None):
    """The role of `record`: its agent type; for a record with an agent id and no type, the
    role of that agent's session in `sessions` (`_join_sessions`), else `unknown` (#1879);
    MAIN_ROLE only for a record with neither, the main session's."""
    if record.get("agent_type"):
        return record["agent_type"]
    agent = record.get("agent_id")
    if not agent:
        return MAIN_ROLE
    entry = (sessions or {}).get(agent)
    return entry["role"] if entry else "unknown"


def work_branch(entry):
    """The work branch of a session (#1879): the `work_branch` of its last stop, by time and
    then file order, that names a ticket, sprint, or changelog branch
    (`session_records.work_branch_shape`); None without one, as for a stop written before."""
    for stop in sorted(entry["stops"], key=lambda item: (_at(item), item.get("_order", 0)),
                       reverse=True):
        if session_records.work_branch_shape(stop.get("work_branch")):
            return stop["work_branch"]
    return None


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
        if not agent or kind in ("decision", "deny_redo", "stated_form", "section_read"):
            continue
        record = dict(record, _order=order)
        entry = sessions[agent]
        if kind == "lead_stop":
            entry["lead_stops"].append(record)
            continue
        # A record without an agent type names no role (#1879): a lead_stop or `unknown` does.
        entry["role"] = entry["role"] or record.get("agent_type")
        if kind == "turn_warning":
            entry["warnings"].append(record)
        else:
            entry["stops" if record.get("event") == "stop" else "starts"].append(record)
            entry["events"].append(record)
    for entry in sessions.values():
        named = next((r["agent_type"] for r in entry["lead_stops"] if r.get("agent_type")), None)
        entry["role"] = entry["role"] or named or "unknown"
    return sessions


def _usage_of(entry):
    """The turns and token sums of a session (#965): those of its last stop that holds all
    five as counts, since each stop's sums cover the session up to it; None without one."""
    for stop in sorted(entry["stops"], key=lambda item: (_at(item), item.get("_order", 0)),
                       reverse=True):
        values = [stop.get(name) for name in USAGE_NAMES]
        if all(isinstance(value, int) and not isinstance(value, bool) and value >= 0
               for value in values):
            return dict(zip(USAGE_NAMES, values))
    return None


def _usage_row(agent, entry):
    """One session's row of the token report: its role, runtime, ticket (`ticket_of` over
    its records, else over its `work_branch`, #1879, else NO_TICKET), and its sums, or why it
    has none: NO_USAGE_RUNTIME for a runtime outside USAGE_RUNTIMES, else NOT_RECORDED."""
    seen = sorted(entry["events"] + entry["warnings"], key=_at)
    runtime = next((record["runtime"] for record in seen if record.get("runtime")), None)
    ticket = next(filter(None, (ticket_of(record.get("branch"), record.get("worktree"))
                                for record in entry["stops"] + entry["starts"]
                                + entry["warnings"])), None)
    ticket = ticket or ticket_of(work_branch(entry)) or NO_TICKET
    usage = _usage_of(entry)
    why = None
    if usage is None:
        why = NO_USAGE_RUNTIME if runtime and runtime not in USAGE_RUNTIMES else NOT_RECORDED
    return dict({"agent_id": agent, "role": entry["role"], "runtime": runtime,
                 "ticket": ticket, "recorded": usage is not None, "why": why},
                **(usage or dict.fromkeys(USAGE_NAMES)))


def _usage_group(rows):
    """The sums of `rows` (`_usage_row`): the sessions, those recorded, those not
    (`not_recorded`, of which `no_usage_runtime` ran on a runtime that writes no usage), and
    `partial`, true when a session of the group adds nothing to the sums."""
    held = [row for row in rows if row["recorded"]]
    group = {"sessions": len(rows), "recorded": len(held),
             "not_recorded": len(rows) - len(held),
             "no_usage_runtime": sum(1 for row in rows if row["why"] == NO_USAGE_RUNTIME),
             "partial": len(held) < len(rows)}
    group.update({name: sum(row[name] for row in held) for name in USAGE_NAMES})
    return group


def token_report(rows):
    """The token report (#965) of the session rows `rows`: the rows, their sums per role and
    per ticket (NO_TICKET last), the total, the byte cap past which a transcript is not
    read, and the fact that the main session, which writes no stop record, is not in it."""
    by_role, by_ticket = defaultdict(list), defaultdict(list)
    for row in rows:
        by_role[row["role"]].append(row)
        by_ticket[row["ticket"]].append(row)
    tickets = sorted(by_ticket, key=lambda name: (name == NO_TICKET, name))
    return {"sessions": rows,
            "by_role": {role: _usage_group(by_role[role]) for role in sorted(by_role)},
            "by_ticket": {ticket: _usage_group(by_ticket[ticket]) for ticket in tickets},
            "total": _usage_group(rows),
            "cap_bytes": session_records.TRANSCRIPT_USAGE_BYTES,
            "main_session": "not recorded"}


def skill_tree(directory):
    """The skill files under `directory` (a `.agents/skills`), as (skill, section, name) in
    order: each skill's `SKILL.md` (section None), then its `references/<N>-<slug>.md` by
    number; `name` is the path under `directory`. None when it is no directory."""
    try:
        skills = sorted(path for path in Path(directory).iterdir() if path.is_dir())
    except (TypeError, OSError):
        return None
    found = []
    for skill in skills:
        if (skill / "SKILL.md").is_file():
            found.append((skill.name, None, f"{skill.name}/SKILL.md"))
        try:
            files = [path for path in (skill / "references").iterdir() if path.is_file()]
        except OSError:
            continue
        numbered = [(int(match.group(1)), path.name) for path in files
                    for match in [_SECTION_FILE.fullmatch(path.name)] if match]
        found += [(skill.name, number, f"{skill.name}/references/{name}")
                  for number, name in sorted(numbered)]
    return found


def section_report(reads, skill_files=None, sessions=None):
    """The section reads (#1829) of the `section_read` records `reads`: per role (MAIN_ROLE
    for the main session), each skill file read with the sessions that read it, its reads,
    and the reads per way (`by_how`: `read`, `skill`, or `command`, a path a shell command
    only named); and `unread`, the names of `skill_files` (`skill_tree`) no record names,
    with `skill_files`, their count. Both are None without `skill_files`.

    A file is a skill and a section number, so the `.claude/skills/` mirror and a renamed
    slug count with the file they copy; it is shown under its name in `skill_files`, else
    under the one the record holds. A session is an agent id, else the runtime session id of
    a record without one (the main session), else one unknown session per role: repeated
    reads raise the reads, never the sessions."""
    names = {(skill, section): name for skill, section, name in skill_files or ()}
    by_role = defaultdict(dict)
    for record in reads:
        skill, section = record["skill"], record.get("section")
        row = by_role[_role(record, sessions)].setdefault((skill, section), {
            "skill": skill, "section": section, "file": None, "seen": set(), "reads": 0,
            "by_how": Counter()})
        if row["file"] is None and (skill, section) not in names:
            held = record.get("file") or ("SKILL.md" if section is None else None)
            row["file"] = f"{skill}/{held}" if held else f"{skill} Section {section}"
        agent = record.get("agent_id")
        row["seen"].add(("agent", agent) if agent else ("session", record.get("session")))
        row["reads"] += 1
        row["by_how"][record.get("how") or "unknown"] += 1
    report = {}
    for role in sorted(by_role):
        rows = sorted(by_role[role].items(),
                      key=lambda item: (item[0][0], item[0][1] is not None, item[0][1] or 0))
        report[role] = [{"skill": row["skill"], "section": row["section"],
                         "file": names.get(key) or row["file"], "sessions": len(row["seen"]),
                         "reads": row["reads"], "by_how": dict(sorted(row["by_how"].items()))}
                        for key, row in rows]
    named = {key for rows in by_role.values() for key in rows}
    unread = None if skill_files is None else [
        name for skill, section, name in skill_files if (skill, section) not in named]
    return {"by_role": report, "unread": unread, "tree": None,
            "skill_files": None if skill_files is None else len(skill_files)}


def summarise(records, sprint=None, since=None, top=10, table=None, verdicts=None,
              config=None, launches=None, skill_files=None):
    """The summary of `records` for `sprint` (a sprint key, `15` or `15d`; an integer is read
    as its digits) and from `since` (YYYY-MM-DD); `table` is {agent id: sprint key} from the
    Lead's Sessions tables (`sessions_table_sprints`), and
    `verdicts` the reviewer verdict records (`load_verdicts`) the route escapes are read
    against. `config` is the config whose `model_routing.models` maps each tier's model, and
    `launches` the launched roles (`load_launches`), for the model report (#1173).
    `skill_files` is the skill tree (`skill_tree`) the unread skill files are read against
    (#1829). `records_matched` counts the records the selection holds, and `no_record_matched` is
    true when a sprint or a date was asked for and it holds none (#1713)."""
    every_record, start = records, None
    if sprint is not None:
        sprint = sprint_key(sprint) or str(sprint)
    table = {agent: sprint_key(named) for agent, named in (table or {}).items()}
    if since is not None:
        start = datetime.fromisoformat(since).replace(tzinfo=timezone.utc)
        records = [r for r in records if (_time(r.get("time")) or start) >= start]

    decided = {}
    matched = 0
    unidentified = defaultdict(lambda: {"starts": 0, "stops": 0})
    for record in records:
        agent, kind = record.get("agent_id"), record["record"]
        if not agent:
            # A subagent's start or stop with no agent id (#1221) is counted for its role
            # and joined to nothing: two such subagents are never one session.
            if kind in ("session", "turn_warning", "lead_stop") and sprint in (
                    None, sprint_of_location(record.get("branch"), record.get("worktree"))):
                matched += 1
                if kind == "session" and record.get("agent_type"):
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
        # The work branch its last stop names (#1879) outranks the table, a lead_stop and a
        # decision: the stop hook read it in the session's own checkout.
        found = sprint_of_location(work_branch(entry))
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
    open_sessions, lead_stops, warnings, usage_rows = [], [], Counter(), []
    for agent, entry in sessions.items():
        if sprint is not None and sprints[agent] != sprint:
            continue
        matched += len(entry["events"]) + len(entry["warnings"]) + len(entry["lead_stops"])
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
        usage_rows.append((_at(min(entry["events"] + entry["warnings"], key=_at)), agent,
                           _usage_row(agent, entry)))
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
        matched += 1
        action, command = record.get("action"), record.get("command") or ""
        actions[action] += 1
        if action == "ask":
            asks[command_word(command)] += 1
        elif action == "deny":
            by_command[command_word(command)] += 1
            by_reason[record.get("reason") or ""] += 1
            by_role[_role(record, sessions)] += 1
            commands[command] += 1

    # A deny_redo record (#1238) and a stated_form record (#1656) count for their role in the
    # sprint their branch names, else in their session's sprint, as a decision does.
    redos, forms = Counter(), Counter()
    for record in records:
        if record["record"] not in ("deny_redo", "stated_form"):
            continue
        own = sprint_of(record.get("branch"))
        if own is None:
            own = sprints.get(record.get("agent_id"))
        if sprint is None or own == sprint:
            matched += 1
            (redos if record["record"] == "deny_redo" else forms)[_role(record, sessions)] += 1

    # A section_read record (#1829) counts in the sprint its branch names (the main session
    # on the sprint branch), else in its session's sprint, as a decision does.
    reads = [record for record in records if record["record"] == "section_read"
             and (sprint is None
                  or (sprint_of_location(record.get("branch"), record.get("worktree"))
                      or sprints.get(record.get("agent_id"))) == sprint)]
    matched += len(reads)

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
    escapes = route_escapes(every_record, verdicts or [], sprint, start)
    matched += sum(row["routes"] for row in escapes)

    return {
        "records_matched": matched,
        "no_record_matched": not matched and (sprint is not None or since is not None),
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
        "stated_forms": dict(sorted(forms.items())),
        "route_escapes": escapes,
        # In the order of the model report: by first record, then by agent id.
        "tokens": token_report([row for _, _, row in
                                sorted(usage_rows, key=lambda each: each[:2])]),
        "section_reads": section_report(reads, skill_files, sessions),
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


def _scope(summary):
    """The selection in words: `Sprint 15d`, `since 2026-12-01`, both, or `All records`."""
    flt = summary["filter"]
    return " ".join(filter(None, (f"Sprint {flt['sprint']}" if flt["sprint"] is not None else "",
                                  f"since {flt['since']}" if flt["since"] else ""))) or "All records"


def render_text(summary, path, skipped):
    scope = _scope(summary)
    lines = [f"{scope} ({path})"]
    if summary.get("no_record_matched"):
        # An empty report is not a clean one (#1713): say that nothing was selected.
        lines.append(f"No record matched {_show(scope)}: every empty list below means no "
                     "record, not no sessions, denies or routes.")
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
    # The runs a stated form allowed (#1656), apart from the deny redos.
    lines += ["", "Stated-form runs per role:"]
    forms = summary.get("stated_forms") or {}
    if not forms:
        lines.append("  none")
    lines += [f"  {_show(name)}: {count}" for name, count in forms.items()]
    lines += _token_lines(summary.get("tokens") or token_report([]))
    lines += _section_lines(summary.get("section_reads") or section_report([]))
    return "\n".join(lines) + "\n"


def _section_lines(reads):
    """The section reads (#1829) as text, added after the existing sections."""
    lines = ["", "Skill files read per role (the sessions that read each file, and its reads; "
                 "a `command` read is a path a shell command named, not a certain read):"]
    if not reads["by_role"]:
        lines.append("  none")
    for role, rows in reads["by_role"].items():
        lines.append(f"  {_show(role)}:")
        for row in rows:
            ways = ", ".join(f"{_show(how)} {count}" for how, count in row["by_how"].items())
            lines.append(f"    {_show(row['file'])}: {row['sessions']} session(s), "
                         f"{row['reads']} read(s) ({ways})")
    title = "Skill files no record in the selection names"
    if reads["unread"] is None:
        where = f"no skill tree at {_show(reads['tree'])}" if reads["tree"] else "no skill tree"
        return lines + [f"{title}: not listed, {where}"]
    lines.append(f"{title} ({len(reads['unread'])} of {reads['skill_files']} in "
                 f"{_show(reads['tree'] or 'the skill tree')}):")
    return lines + ([f"  {_show(name)}" for name in reads["unread"]] or ["  none"])


def _sums_text(sums):
    turns, *tokens = (f"{label} {sums[name]}" if name != "turns" else f"{sums[name]} {label}"
                      for name, label in zip(USAGE_NAMES, USAGE_LABELS))
    return f"{turns}; {', '.join(tokens)}"


def _group_text(group):
    """One line of sums for a role, a ticket, or the selection: its sums, over how many of
    its sessions, and how many recorded no tokens; `-- partial` when any did not."""
    missing = f"{NOT_RECORDED}: {group['not_recorded']}"
    if group["no_usage_runtime"]:
        missing += f" ({group['no_usage_runtime']} on a runtime that writes no usage)"
    return (f"{_sums_text(group)}; over {group['recorded']} of {group['sessions']} "
            f"session(s); {missing}" + (" -- partial" if group["partial"] else ""))


def _token_lines(tokens):
    """The token report (#965) as text, added after the existing sections."""
    lines = ["", "Tokens and turns per session (each from its last stop that holds them):"]
    if not tokens["sessions"]:
        lines.append("  none")
    for row in tokens["sessions"]:
        ticket = NO_TICKET if row["ticket"] == NO_TICKET else f"ticket {row['ticket']}"
        if row["recorded"]:
            held = _sums_text(row)
        else:
            held = ("this runtime writes no usage" if row["why"] == NO_USAGE_RUNTIME
                    else NOT_RECORDED)
        lines.append(f"  {_show(row['agent_id'])} ({_show(row['role'])}, "
                     f"{_show(row['runtime'] or 'unknown runtime')}, {_show(ticket)}): {held}")
    for title, key in (("Tokens and turns per role:", "by_role"),
                       ("Tokens and turns per ticket:", "by_ticket")):
        lines.append(title)
        if not tokens[key]:
            lines.append("  none")
        lines += [f"  {_show(name)}: {_group_text(group)}"
                  for name, group in tokens[key].items()]
    lines.append(f"Tokens and turns in total: {_group_text(tokens['total'])}")
    lines.append("The main session's tokens are not recorded (it writes no stop record), so "
                 "no total here holds the Lead's.")
    lines.append(f"`{NOT_RECORDED}`: the session's transcript was missing, unreadable or over "
                 f"{tokens['cap_bytes'] // (1024 * 1024)} MiB at its stop, its stop was "
                 "written before the fields existed, or it has no stop.")
    return lines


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
    for role, count in summary.get("stated_forms", {}).items():
        yield ["stated_forms", role, count]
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
    tokens = summary.get("tokens") or token_report([])
    for row in tokens["sessions"]:
        yield ["tokens_session", f"{row['agent_id']} ticket", row["ticket"]]
        if not row["recorded"]:
            yield ["tokens_session", f"{row['agent_id']} not_recorded", row["why"]]
            continue
        for name in USAGE_NAMES:
            yield ["tokens_session", f"{row['agent_id']} {name}", row[name]]
    groups = [("tokens_role", f"{name} ", group) for name, group in tokens["by_role"].items()]
    groups += [("tokens_ticket", f"{name} ", group)
               for name, group in tokens["by_ticket"].items()]
    for section, prefix, group in [*groups, ("tokens_total", "", tokens["total"])]:
        for name in (*USAGE_NAMES, "sessions", "recorded", "not_recorded", "no_usage_runtime"):
            yield [section, prefix + name, group[name]]
        yield [section, prefix + "partial", int(group["partial"])]
    yield ["tokens_main_session", "main", tokens["main_session"]]
    reads = summary.get("section_reads") or section_report([])
    for role, rows in reads["by_role"].items():
        for row in rows:
            key = f"{role} {row['file']} "
            yield ["section_reads", key + "sessions", row["sessions"]]
            yield ["section_reads", key + "reads", row["reads"]]
            for how, count in row["by_how"].items():
                yield ["section_reads", key + how, count]
    if reads["unread"] is not None:
        for name in reads["unread"]:
            yield ["section_unread", name, 1]
        yield ["section_skill_files", "listed", reads["skill_files"]]
        yield ["section_skill_files", "unread", len(reads["unread"])]
    if summary.get("no_record_matched"):
        yield ["no_record_matched", _scope(summary), 1]


def default_file(start):
    return session_records.records_file(start)


def _date(text):
    try:
        datetime.strptime(text, "%Y-%m-%d")
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a date (YYYY-MM-DD): {text!r}") from None
    return text


def _sprint(text):
    key = sprint_key(text)
    if key is None:
        raise argparse.ArgumentTypeError(
            f"not a sprint (a number, or a number and one lowercase letter): {text!r}")
    return key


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
    parser.add_argument("--sprint", type=_sprint,
                        help="only records of this sprint: its number, with the letter of a "
                             "lettered sprint (15, 15d)")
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
    parser.add_argument("--skills", type=Path,
                        help="the skill tree whose files no record names are listed "
                             "(default: .agents/skills of this script's checkout)")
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
    skills = args.skills or Path(__file__).resolve().parents[1] / SKILL_TREE
    summary = summarise(records, sprint=args.sprint, since=args.since, top=args.top,
                        table=sessions_table_sprints(tasks), verdicts=load_verdicts(verdicts),
                        config=_json_object(config) if config else {},
                        launches=load_launches(launches), skill_files=skill_tree(skills))
    summary["section_reads"]["tree"] = str(skills)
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
