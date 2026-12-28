#!/usr/bin/env python3
"""Check that a sprint may be dispatched: sprint label, approval, ticket sections, capacity, and cleanup.

The Lead runs it before it cuts a sprint branch (`agile-workflow` Section 3), and
`scripts/sprint_sync.py --issue <sprint-issue>` runs it before each dispatch (`agent-delivery`
Section 7), so the preflight of `agent-delivery` Section 1 is checked, not only read. It reads
the sprint issue and its open ticket sub-issues and fails:
- when the sprint issue lacks the `sprint` label (`agile-workflow` Section 3, `project_sync.py`);
- in `delegated` mode (`delivery_mode` in .agents/config.json), while the sprint issue or an
  open ticket still carries the `proposed` label: the maintainer has not approved the scope;
- when the sprint has no open ticket sub-issue;
- for each open issue the `Issues` column of the `## Tickets` table names that is not a
  sub-issue of the sprint: every check below reads only the sub-issues, `proposed` among them,
  so the line names `python3 scripts/sprint_issues.py --apply <sprint> <ticket>` (#1124). When
  the sprint has a milestone and a `**Sprint branch**:` line, an open issue of that milestone
  without a parent, whose `**Ticket branch**:` line fits the sprint's number and which the
  table does not list, only warns: it may have been returned to the backlog (template ADR
  0017);
- for each open sub-issue of the sprint that the `Issues` column of the `## Tickets` table does
  not list, since the capacity rule counts only the table: the line names `python3
  scripts/sprint_issues.py --apply --unlink <sprint> <ticket>`, which takes it out of the sprint
  (#1336). The changelog and release issues are exempt;
- for each open ticket whose body lacks a `## User Story`, `## Acceptance Criteria` or
  `## Definition of Done` heading outside a code fence (`agile-workflow` Section 1), or whose
  first line is not the `**Ticket branch**:` line `scripts/sprint_issues.py` accepts, or that
  has a `**Resolves**:` line outside a code fence not of the form `**Resolves**: #<n>[, #<m>]`
  (#754, #794; `lib/fences.py` holds the one fence reader, `unfenced_lines`, #1505), or whose
  `## User Story` section, outside a code fence, is not exactly the three lines
  `As a|an|the <role>,`, `I want <capability>,` and `so that <outcome / value>` (#917;
  surrounding blank lines and trailing spaces are ignored), or whose `## Acceptance Criteria`
  holds an item without its `**AC<n>**` id, an id followed by a colon, a duplicated id, or no
  item, or comes twice, outside a code fence (#1163; `scripts/lib/acceptance.py` is the one
  reader of the ids, and names a ticket's items without ids in one message with the fix
  once, #1327). The sprint
  changelog issue and the release issue (`docs/sprint-<N>-changelog`, `chore/release-<semver>`
  branch lines) are bookkeeping, not tickets: they need no ticket sections;
- when the sprint issue has no `## Tickets` table with `Issues`, `Phases` and `Wave` columns,
  when a row's `Issues` cell names no `#<n>` (the same-wave ownership check reads that column;
  #1343), when the
  `Phases` column totals more than 9 (each cell's opening number read exactly, `1.5` as 1.5,
  and the total printed with a decimal only when it has one; #1343), or when one wave (the number that opens a `Wave` cell, as
  in `2 (after 42.1)`) holds more tickets than `max_parallel_implementers` (default 3). It only
  warns on a row whose `Phases` number is above 3, the ticket rule of `agile-workflow` Section 2
  (one issue may be planned as two tickets in one row), and, for a sprint with a milestone, on a
  total 2 or more phases below the capacity while the milestone holds an open ticket without a
  parent or the `proposed` label that would fit: it names each, with the phases its
  `## Plan note` states, and one that states more than are left does not fit (#1336);
- for each open sprint ticket, a well-formed `**Owns**:` line in `## Plan note`, and no
  unscoped overlap within a wave (scoped overlap warns; template ADR 0064). Items that
  tickets in two or more waves own and that overlap, by the same path or by directory or glob
  containment (`items_overlap` of `scripts/lib/owns.py`), only warn, naming the paths and the
  waves: a hotspot file to split before planning waves (#989, #1580, `agile-workflow`
  Section 2, Hotspot files); `shared_paths` entries are left out;
- when the sprint issue has a milestone and an open ticket's `**Resolves**:` line names an
  open issue of this repository without a milestone: `scripts/sprint_issues.py --apply` gives
  it the sprint's, so the release closes it (#935). One in another milestone warns, naming the
  ticket, the issue and both milestones, since the maintainer decides whether it moves; a
  closed issue, or one now in another repository, is noted and not checked;
- while `scripts/agents_clean.py --check`, run in the current repository, finds leftovers of
  agent work (a merged worktree or branch, a prunable worktree entry, stale ephemeral
  documentation under `docs/drafts/prs/` or `docs/tasks/`, a stale lock, a branch
  `gh` could not judge, or an unregistered `.claude/worktrees/agent-*` directory), or cannot
  run: each leftover is named with the command that clears it (#744, #868).

It only warns while merged ticket heads of earlier sprints are still on origin, naming
`python3 scripts/agents_clean.py --remote --delete --sprint <issue>` for each such sprint
(#1317): the judgement is `agents_clean.py --remote`'s, of at most `MAX_JUDGED_HEADS` heads,
and a listing error, or a checkout without an `origin` remote, never fails the preflight.
Under `remote_cleanup: ci` (#1494) the warning says CI deletes them when the sprint PR merges
and names the sweep and that command only as fallbacks.

It runs the Owns trace of each open ticket with a well-formed `**Owns**:` line
(`scripts/owns_trace.py`, `agile-workflow` Section 2, Ticket ownership; #1580) in the current
repository, with the values of the ticket's `**Values**:` line, and prints its class 1 to 3
candidates: the files that import an owned module, the tests that run or name an owned file,
and the files that hold a changed value. It only warns, once per candidate, while no
`**Trace**:` line of the ticket's `## Plan note` names the file (or a directory or glob that
holds it) with its reason, and on a ticket whose `## Acceptance Criteria` say "every caller",
"every copy" or "every reader" while its `## Plan note` has no `**Values**:` line. A trace
that cannot run warns once.

Closed tickets are not checked. It never writes: every `gh` call is a read, it needs no
`project` scope, and `agents_clean.py --check` changes nothing. The repository is the one
`scripts/sprint_issues.py` uses.

Exit codes: 0 every check passes; 1 a check failed, or a gh call failed (each is named); 2 usage
error.

Usage: scripts/sprint_preflight.py <sprint-issue>
"""
import argparse
import json
import re
import subprocess
import sys
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import agents_clean  # noqa: E402
import owns_trace  # noqa: E402
from lib import acceptance  # noqa: E402
from lib.branches import (  # noqa: E402
    CHANGELOG_BRANCH, SPRINT_ID, TICKET_SPRINT_ID, ticket_kind, ticket_line_branch,
)
from lib.owns import (  # noqa: E402
    items_overlap, own_items, owns_path, owns_problem, plan_values, trace_dispositions,
)
from sprint_issues import (  # noqa: E402
    PATCH_FORMS, SPRINT_LINE, TICKET_FORMS, GhError, cells, gh_json, load_shared_paths,
    milestone_name, positive, read_resolved, repository, resolved_numbers, resolves_problem,
    section, ticket_branch, ticket_waves, unfenced_lines, wave_overlap_problems,
)

CONFIG = Path(__file__).resolve().parents[1] / ".agents" / "config.json"
AGENTS_CLEAN = Path(__file__).resolve().parent / "agents_clean.py"
LEFTOVER = "Leftover: "
CLEAN_TIMEOUT = 120  # seconds
MAX_JUDGED_HEADS = 10  # `gh pr list` calls of the earlier sprints' heads check (#1317)
REQUIRED_SECTIONS = ("User Story", "Acceptance Criteria", "Definition of Done")
MAX_PHASES = 9  # `agile-workflow` Section 3, capacity rule
MAX_TICKET_PHASES = 3  # `agile-workflow` Section 2, a ticket's phases
MIN_SPARE = 2  # spare phases from which a fitting backlog ticket is named (#1336)
PHASE_WORDS = ("one", "two", "three", "four", "five", "six", "seven", "eight", "nine")
STATED_PHASES = re.compile(rf"\b(\d+|{'|'.join(PHASE_WORDS)})\s+phases?\b", re.IGNORECASE)
DEFAULT_PARALLEL = 3  # `agent-delivery` Section 7
PROPOSED = "proposed"
SPRINT = "sprint"
HEADING = re.compile(r"^ {0,3}(#{1,6})[ \t]+(.*?)[ \t#]*$")
LEADING_NUMBER = re.compile(r"^\s*(\d+)\b")
# A `Phases` cell opens with a whole or decimal number: `1.5` is 1.5, not 1 (#1343).
PHASES_NUMBER = re.compile(r"^\s*(\d+(?:\.\d+)?)\b")
ISSUE_NUMBER = re.compile(r"#([1-9]\d*)")
SPRINT_BRANCH_LINE = re.compile(r"^\*\*Sprint branch\*\*: `([^`\s]+)`", re.MULTILINE)
STORY_LINES = (  # `agile-workflow` Section 1: one pattern per line of the user story
    ("`As a`, `As an` or `As the`, ending with a comma", re.compile(r"^As (?:a|an|the) \S.*,$")),
    ("`I want`, ending with a comma", re.compile(r"^I want \S.*,$")),
    ("`so that`", re.compile(r"^so that \S.*$")),
)
# A criterion that covers every one of a kind needs the values whose copies the trace finds.
EVERY_KIND = re.compile(r"\bevery\s+(caller|copy|reader)\b", re.IGNORECASE)
OWNERSHIP_RULE = "`agile-workflow` Section 2, Ticket ownership"
STORY_SHAPE = ("its `## User Story` must be these three lines, outside a code fence "
               "(`agile-workflow` Section 1):\n"
               "    As a <role>,\n    I want <capability>,\n    so that <outcome / value>.")


def load_config():
    try:
        return json.loads(CONFIG.read_text())
    except (OSError, ValueError):
        return {}


def headings(body, level=2):
    """The text of each heading of `level` outside code fences."""
    found = []
    for line in unfenced_lines(body):
        match = HEADING.match(line)
        if match and len(match.group(1)) == level:
            found.append(match.group(2).strip())
    return found


def story_problem(body):
    """Why the `## User Story` section of `body` is not the three-line story; None when it is,
    or when the section is missing (the heading check names that)."""
    lines = section(body, "User Story")
    if lines is None:
        return None
    lines = [line.rstrip() for line in lines]
    while lines and not lines[0]:
        lines.pop(0)
    while lines and not lines[-1]:
        lines.pop()
    if len(lines) != len(STORY_LINES):
        return f"{STORY_SHAPE}\n  It has {len(lines)} line(s) instead."
    for position, (line, (expected, pattern)) in enumerate(zip(lines, STORY_LINES), 1):
        if not pattern.match(line):
            return f"{STORY_SHAPE}\n  Its line {position} does not start with {expected}: {line!r}"
    return None


def labels(issue):
    return {(label.get("name") if isinstance(label, dict) else label)
            for label in issue.get("labels") or []}


def phases_of(cell):
    """The phases that open a `Phases` cell, exactly (`1.5`; `3 (about 2.5)` is 3), or None."""
    found = PHASES_NUMBER.match(cell or "")
    return Decimal(found.group(1)) if found else None


def shown(phases):
    """A phase count as printed: `8`, or `7.5` when it has a fraction (#1343)."""
    if phases == phases.to_integral_value():
        return str(int(phases))
    return str(phases.normalize())


def capacity(body, limit):
    """The capacity problems of the sprint body's `## Tickets` table, and its phase total."""
    lines = section(body, "Tickets")
    if lines is None:
        return ["the sprint issue has no `## Tickets` table outside a code fence"], None
    table = [line for line in lines if line.strip().startswith("|")]
    if len(table) < 2:
        return ["the `## Tickets` section of the sprint issue holds no table"], None
    header = cells(table[0])
    # Without `Issues`, `ticket_waves` reads no ticket and the same-wave ownership check of
    # template ADR 0064 would pass unseen (#1343).
    missing = [name for name in ("Issues", "Phases", "Wave") if name not in header]
    if missing:
        return [f"the `## Tickets` table has no `{name}` column" for name in missing], None
    issues_at = header.index("Issues")
    phases_at, wave_at = header.index("Phases"), header.index("Wave")
    problems, total, waves = [], Decimal(0), {}
    for row in table[2:]:
        values = cells(row)
        name = values[0] if values else row.strip()
        listed = values[issues_at] if issues_at < len(values) else ""
        if not ISSUE_NUMBER.search(listed):
            problems.append(f"the `## Tickets` row {name!r} names no issue (`#<n>`) in its "
                            f"`Issues` column ({listed!r}), so the same-wave ownership check "
                            "cannot read it")
        for column, at in (("Phases", phases_at), ("Wave", wave_at)):
            value = values[at] if at < len(values) else ""
            if column == "Phases":
                number = phases_of(value)
                total += number or 0
            else:
                number = LEADING_NUMBER.match(value)
                if number is not None:
                    waves[int(number.group(1))] = waves.get(int(number.group(1)), 0) + 1
            if number is None:
                problems.append(f"the `## Tickets` row {name!r} has no number in its "
                                f"`{column}` column ({value!r})")
    if total > MAX_PHASES:
        problems.append(f"the `## Tickets` table totals {shown(total)} phases, above the sprint "
                        f"capacity of {MAX_PHASES} (`agile-workflow` Section 3)")
    for wave, count in sorted(waves.items()):
        if limit is not None and count > limit:
            problems.append(f"wave {wave} holds {count} tickets, above "
                            f"max_parallel_implementers ({limit})")
    return problems, total


def ticket_problems(ticket, patch, delegated):
    problems = []
    number = ticket.get("number")
    if delegated and PROPOSED in labels(ticket):
        problems.append(f"#{number}: it is still labelled `{PROPOSED}`: the maintainer has not "
                        "approved it")
    body = ticket.get("body") or ""
    if ticket_branch(body, patch) is None:
        forms = PATCH_FORMS if patch else TICKET_FORMS
        problems.append(f"#{number}: the first line of its body is not {forms}")
        return problems
    resolves = resolves_problem(body)
    if resolves:
        problems.append(f"#{number}: {resolves}")
    if ticket_kind(ticket_line_branch(body)) is None:
        return problems  # the sprint changelog or the release issue
    present = set(headings(body))
    for title in REQUIRED_SECTIONS:
        if title not in present:
            problems.append(f"#{number}: it has no `## {title}` heading outside a code fence "
                            "(`agile-workflow` Section 1)")
    story = story_problem(body)
    if story:
        problems.append(f"#{number}: {story}")
    problems.extend(f"#{number}: {problem}" for problem in acceptance.problems(body))
    owns = owns_problem(body)
    if owns:
        problems.append(f"#{number}: {owns}")
    return problems


def resolved_findings(ticket, base, repo, sprint_number, milestone):
    """The problems, warnings and notes of the issues an open ticket resolves (#935).

    A resolved issue without a milestone fails: `sprint_issues.py --apply` gives it the
    sprint's. One in another milestone warns, naming both: the maintainer decides whether it
    moves. A closed issue, or one now in another repository, is noted and not checked.
    """
    problems, warnings, notes = [], [], []
    number = ticket.get("number")
    body = ticket.get("body") or ""
    if resolves_problem(body):
        return problems, warnings, notes  # ticket_problems names the malformed line
    for resolved_number in resolved_numbers(body):
        try:
            resolved, skipped = read_resolved(base, repo, resolved_number)
        except GhError as error:
            problems.append(f"#{number}: its resolved issue #{resolved_number}: {error}")
            continue
        kept = resolved.get("milestone")
        if skipped:
            notes.append(f"#{resolved_number} (resolved by #{number}) is not checked: {skipped}")
        elif not kept:
            problems.append(
                f"#{number}: it resolves #{resolved_number}, which has no milestone: run "
                f"`python3 scripts/sprint_issues.py --apply {sprint_number} {number}` to give it "
                f"the sprint's milestone {milestone_name(milestone)}, so the release closes it")
        elif kept.get("number") != milestone.get("number"):
            warnings.append(
                f"Warning: #{number} resolves #{resolved_number}, which is in milestone "
                f"{milestone_name(kept)}, not the sprint's milestone {milestone_name(milestone)}: "
                "it closes with its own release unless the maintainer moves it")
    return problems, warnings, notes


def listed_issues(body):
    """Every issue number the `Issues` column of the sprint's `## Tickets` table names, in
    order (a cell may name several; the `Wave` column's `after #<n>` is not a listing)."""
    lines = section(body or "", "Tickets")
    table = [line for line in lines or () if line.strip().startswith("|")]
    if len(table) < 2 or "Issues" not in cells(table[0]):
        return []
    at = cells(table[0]).index("Issues")
    found = []
    for row in table[2:]:
        values = cells(row)
        if at < len(values):
            found.extend(int(n) for n in ISSUE_NUMBER.findall(values[at]) if int(n) not in found)
    return found


def unlinked_problems(base, sprint_number, listed, linked):
    """A problem for each open issue the `## Tickets` table lists that is not a sub-issue of
    the sprint: every per-ticket check, `proposed` among them, reads only the sub-issues
    (#1124). A closed one is done and not checked."""
    problems = []
    for number in listed:
        if number in linked:
            continue
        try:
            listed_issue = gh_json("api", f"{base}/{number}")
        except GhError as error:
            problems.append(f"#{number} (listed in the `## Tickets` table): {error}")
            continue
        if (listed_issue.get("state") or "open").lower() != "open":
            continue
        problems.append(
            f"#{number}: the `## Tickets` table lists it, but it is not a sub-issue of sprint "
            f"#{sprint_number}, so no ticket check ran on it: link it with `python3 "
            f"scripts/sprint_issues.py --apply {sprint_number} {number}` "
            "(`agile-workflow` Section 3)")
    return problems


def lists_issues(body):
    """Whether the sprint's `## Tickets` table has an `Issues` column to read."""
    lines = section(body or "", "Tickets")
    table = [line for line in lines or () if line.strip().startswith("|")]
    return len(table) >= 2 and "Issues" in cells(table[0])


def bookkeeping(ticket, patch):
    """Whether `ticket` is the sprint's changelog or release issue: its branch line is accepted
    and names no ticket branch (`scripts/sprint_issues.py`, `ticket_branch`)."""
    body = ticket.get("body") or ""
    return ticket_branch(body, patch) is not None and ticket_kind(ticket_line_branch(body)) is None


def unlisted_sub_issue_problems(sprint_number, body, tickets, patch):
    """A problem for each open ticket sub-issue that the `Issues` column of the `## Tickets`
    table does not list: the capacity rule sums only the table, so an unlisted ticket is work
    the total does not count (#1336). The changelog and release issues are exempt; a missing
    table or column is named by `capacity` instead."""
    if not lists_issues(body):
        return []
    listed = set(listed_issues(body))
    return [f"#{ticket.get('number')}: it is an open sub-issue of sprint #{sprint_number}, but "
            "the `Issues` column of its `## Tickets` table does not list it, so the capacity "
            "does not count it: add its row, or take it out of the sprint with `python3 "
            f"scripts/sprint_issues.py --apply --unlink {sprint_number} {ticket.get('number')}` "
            "(`agile-workflow` Section 3)"
            for ticket in tickets
            if ticket.get("number") not in listed and not bookkeeping(ticket, patch)]


def sprint_id(body):
    """The sprint number of the `**Sprint branch**:` line, or None (a patch sprint)."""
    line = SPRINT_BRANCH_LINE.search(body or "")
    found = SPRINT_ID.match(line.group(1)) if line else None
    return found.group(1) if found else None


def fits(branch, number):
    """Whether a ticket on `branch` is a ticket or the changelog of sprint `number`."""
    found = TICKET_SPRINT_ID.match(branch or "") or CHANGELOG_BRANCH.match(branch or "")
    return bool(found and number and found.group(1) == number)


def unlisted_warnings(base, sprint_number, body, milestone, listed, linked):
    """A warning for each open parentless issue of the sprint's milestone whose ticket branch
    fits the sprint, that the `## Tickets` table does not list and that is not a sub-issue of
    the sprint: a ticket created by hand and not added (#1124). Only a warning, since a ticket
    may be returned to the backlog (template ADR 0017)."""
    number = sprint_id(body)
    if number is None:
        return []
    pages = gh_json("api", "--paginate", "--slurp",
                    f"{base}?milestone={milestone['number']}&state=open&per_page=100")
    warnings = []
    for item in (item for page in pages for item in page):
        found = item.get("number")
        branch = ticket_line_branch(item.get("body") or "")
        if (found == sprint_number or found in listed or found in linked
                or item.get("pull_request") or item.get("parent_issue_url")
                or SPRINT in labels(item) or not fits(branch, number)):
            continue
        warnings.append(
            f"Warning: #{found} names ticket branch {branch} of this sprint, but the "
            f"`## Tickets` table of sprint #{sprint_number} does not list it and it has no "
            f"parent: add its row and link it with `python3 scripts/sprint_issues.py --apply "
            f"{sprint_number} {found}`, unless it was returned to the backlog "
            "(template ADR 0017)")
    return warnings


def row_phase_warnings(body):
    """A warning for each `## Tickets` row whose `Phases` number is above the 3-phase ticket
    rule (`agile-workflow` Section 2). Only a warning: one issue may be planned as two tickets in
    one row (#1336). A missing table or number is named by `capacity`."""
    lines = section(body or "", "Tickets")
    table = [line for line in lines or () if line.strip().startswith("|")]
    if len(table) < 2 or "Phases" not in cells(table[0]):
        return []
    at = cells(table[0]).index("Phases")
    warnings = []
    for row in table[2:]:
        values = cells(row)
        number = phases_of(values[at]) if at < len(values) else None
        if number is not None and number > MAX_TICKET_PHASES:
            warnings.append(
                f"Warning: the `## Tickets` row {values[0]!r} plans {shown(number)} phases, "
                f"above the {MAX_TICKET_PHASES}-phase ticket rule (`agile-workflow` Section 2): "
                "split the ticket, unless the row already holds more than one")
    return warnings


def stated_phases(body):
    """The phase count the `## Plan note` of a ticket states (`Two phases.`), or None."""
    for line in section(body or "", "Plan note") or ():
        found = STATED_PHASES.search(line)
        if found:
            word = found.group(1).lower()
            return int(word) if word.isdigit() else PHASE_WORDS.index(word) + 1
    return None


def capacity_warnings(base, sprint_number, body, milestone, total, listed, linked):
    """A warning naming the open, approved tickets of the sprint's milestone without a parent
    that would fit, when the `## Tickets` table totals `MIN_SPARE` or more phases below the
    capacity (#1336). A ticket whose `## Plan note` states more phases than are left does not
    fit; one that states none is named without a count. A ticket whose branch fits this
    sprint is named by `unlisted_warnings` instead. Only a warning: the plan may leave room
    on purpose."""
    if total is None or MAX_PHASES - total < MIN_SPARE:
        return []
    spare = MAX_PHASES - total
    try:
        pages = gh_json("api", "--paginate", "--slurp",
                        f"{base}?milestone={milestone['number']}&state=open&per_page=100")
    except GhError as error:
        return [f"Warning: the tickets of milestone {milestone_name(milestone)} that would fit "
                f"the spare capacity could not be listed: {error}"]
    named, numbers = [], []
    for item in (item for page in pages for item in page):
        found = item.get("number")
        branch = ticket_line_branch(item.get("body") or "")
        if (found == sprint_number or found in listed or found in linked
                or item.get("pull_request") or item.get("parent_issue_url")
                or (item.get("state") or "open").lower() != "open"
                or labels(item) & {SPRINT, PROPOSED} or ticket_kind(branch) is None
                or fits(branch, sprint_id(body))):
            continue
        phases = stated_phases(item.get("body") or "")
        if phases is not None and phases > spare:
            continue
        numbers.append(found)
        named.append(f"#{found}" if phases is None
                     else f"#{found} ({phases} phase{'' if phases == 1 else 's'})")
    if not named:
        return []
    return [f"Warning: the `## Tickets` table totals {shown(total)} phases, {shown(spare)} below "
            f"the sprint capacity of {MAX_PHASES}, and milestone {milestone_name(milestone)} holds open, "
            f"approved tickets without a parent that would fit: {', '.join(named)}; plan one "
            f"with its row and `python3 scripts/sprint_issues.py --apply {sprint_number} "
            f"{numbers[0]}`, or leave the room on purpose (`agile-workflow` Section 3)"]


def head_sprint(branch):
    """The sprint number a ticket or changelog branch belongs to, as an int, or None."""
    found = TICKET_SPRINT_ID.match(branch) or CHANGELOG_BRANCH.match(branch)
    number = found and LEADING_NUMBER.match(found.group(1))
    return int(number.group(1)) if number else None


def sprint_issues_by_branch(base):
    """{sprint branch: sprint issue number} from one page of the `sprint`-labelled issues, or
    None when `gh` cannot list them."""
    try:
        items = gh_json("api", f"{base}?labels={SPRINT}&state=all&per_page=100")
    except GhError:
        return None
    found = {}
    for item in items if isinstance(items, list) else ():
        if not isinstance(item, dict):
            continue
        line = SPRINT_BRANCH_LINE.search(item.get("body") or "")
        if line:
            found.setdefault(line.group(1), item.get("number"))
    return found


def earlier_heads_warnings(base, body, cleanup=None):
    """A warning for each earlier sprint whose merged ticket heads are still on origin, naming
    `agents_clean.py --remote --delete --sprint <issue>` for it (#1317); with `cleanup`, the
    config's `remote_cleanup`, set to `ci` (#1494), it says CI deletes them when the sprint PR
    merges and names the sweep and that command only as fallbacks. The judgement is
    `agents_clean.py --remote`'s (`remote_heads`, `judge_remote`), at most `MAX_JUDGED_HEADS`
    `gh pr list` calls and one issue list. Only warnings: a listing error warns and never fails
    the preflight; a checkout without an `origin` remote has nothing to list."""
    number = sprint_id(body)
    current = number and LEADING_NUMBER.match(number)
    if not current or not agents_clean.try_git("remote", "get-url", "origin")[0]:
        return []
    listing = "`python3 scripts/agents_clean.py --remote`"
    try:
        heads = agents_clean.remote_heads()
    except agents_clean.CleanError as error:
        return [f"Warning: the ticket heads on origin could not be listed, so merged heads of "
                f"earlier sprints were not checked ({error}); list them with {listing}"]
    earlier = [(branch, tip) for branch, tip in heads
               if head_sprint(branch) is not None
               and head_sprint(branch) < int(current.group(1))]
    merged, unjudged = {}, []
    for branch, tip in earlier[:MAX_JUDGED_HEADS]:
        pull, kept = agents_clean.judge_remote(branch, tip)
        if pull:
            merged.setdefault(pull.get("baseRefName") or "", []).append(branch)
        elif kept.startswith(agents_clean.UNJUDGED):
            unjudged.append(branch)
    warnings = []
    issues = sprint_issues_by_branch(base) if merged else {}
    for sprint_branch, branches in sorted(merged.items()):
        issue_number = (issues or {}).get(sprint_branch)
        if not agents_clean.SPRINT_BRANCH.match(sprint_branch):
            command = "python3 scripts/agents_clean.py --remote --delete"
        else:
            command = ("python3 scripts/agents_clean.py --remote --delete --sprint "
                       + (str(issue_number) if issue_number else
                          f"<the sprint issue of {sprint_branch}>"))
        still = (f"Warning: {len(branches)} merged ticket head(s) of PRs into "
                 f"{sprint_branch or 'an unnamed base'}, before this sprint, are still on "
                 f"origin: {', '.join(branches)}; ")
        if cleanup == agents_clean.CI_CLEANUP:
            warnings.append(
                f"{still}they are {agents_clean.CI_DELETES}, so that run kept them; only as "
                f"fallbacks: the maintainer starts the sweep {agents_clean.CI_SWEEP}, or the "
                f"Lead runs `{command}`, which the maintainer confirms at its prompt "
                "(`agent-delivery` Section 9, Remote ticket heads)")
            continue
        warnings.append(
            f"{still}the Lead deletes them with `{command}`, which the maintainer confirms at "
            "its prompt (`agent-delivery` Section 9, Remote ticket heads)")
    if unjudged:
        warnings.append(f"Warning: `gh` could not judge {', '.join(unjudged)} on origin; list "
                        f"the merged heads of earlier sprints with {listing}")
    if len(earlier) > MAX_JUDGED_HEADS:
        warnings.append(f"Warning: {len(earlier) - MAX_JUDGED_HEADS} more ticket head(s) of "
                        f"earlier sprints on origin were not judged here (at most "
                        f"{MAX_JUDGED_HEADS} `gh` calls); list them with {listing}")
    return warnings


def hotspot_warnings(owned, waves, shared_paths=()):
    """A warning for each group of overlapping items that open tickets in two or more waves of
    the sprint own, naming the paths, the waves and their tickets (#989): a file owned across
    waves serialises its tickets, one wave each, so the Lead splits it before planning waves
    (`agile-workflow` Section 2, Hotspot files). Items of different tickets overlap by the rule
    of template ADR 0064 (`items_overlap`: the same path, or directory or glob containment,
    #1580), scopes ignored; an item whose path is a `shared_paths` entry is left out. Only a
    warning, so the exit code stays the one the other checks give."""
    shared = set(shared_paths)
    entries = [(number, waves[number], item) for number, items in sorted(owned.items())
               if waves.get(number) is not None
               for item in items if item["path"] not in shared]
    group = list(range(len(entries)))

    def root(at):
        while group[at] != at:
            at = group[at]
        return at

    for left, (number, _, item) in enumerate(entries):
        for right in range(left + 1, len(entries)):
            if entries[right][0] != number and items_overlap(item, entries[right][2]):
                group[root(right)] = root(left)
    members = {}
    for at, entry in enumerate(entries):
        members.setdefault(root(at), []).append(entry)
    warnings = []
    for found in members.values():
        by_wave = {}
        for number, wave, _ in found:
            if number not in by_wave.setdefault(wave, []):
                by_wave[wave].append(number)
        if len(by_wave) < 2:
            continue
        paths = sorted({item["path"] for _, _, item in found})
        named = ", ".join(f"wave {wave} ({', '.join(f'#{n}' for n in numbers)})"
                          for wave, numbers in sorted(by_wave.items()))
        if len(paths) == 1:
            subject = f"`{paths[0]}` is owned"
        else:
            listed = ", ".join(f"`{path}`" for path in paths[:-1])
            subject = f"{listed} and `{paths[-1]}` overlap and are owned"
        warnings.append(
            f"Warning: {subject} by tickets in {len(by_wave)} waves: {named}; a file "
            "owned across waves runs its tickets one wave each: split it per feature, turn an "
            "exact count into a ratchet, or build a registry from per-feature files, in an "
            "enabling ticket of its own (`agile-workflow` Section 2, Hotspot files)")
    return sorted(warnings)


def trace_root():
    """The top of the repository the trace reads, or a warning when there is none."""
    try:
        return owns_trace.git(".", "rev-parse", "--show-toplevel").strip(), None
    except owns_trace.TraceError as error:
        return None, (f"Warning: the Owns trace of the tickets did not run: {error} "
                      f"(`scripts/owns_trace.py`, {OWNERSHIP_RULE})")


def disposition(dispositions, path):
    """The reason a `**Trace**:` line gives for `path`: a string, "" when a line names it
    without a reason, or None when no line names it."""
    named = [entry["reason"] for entry in dispositions if owns_path([entry], path)]
    reasons = [reason for reason in named if reason]
    return reasons[0] if reasons else ("" if named else None)


def trace_findings(number, body, root):
    """`(lines, warnings)` of the Owns trace of the ticket `number` (#1580): its class 1 to 3
    candidates to print, and a warning for each that no `**Trace**:` line names with its
    reason. A trace that cannot run gives one warning."""
    try:
        found = owns_trace.trace(root, own_items(body), max_per_file=0,
                                 values=plan_values(body) or ())
    except owns_trace.TraceError as error:
        return [], [f"Warning: #{number}: its Owns trace did not run: {error}"]
    dispositions = trace_dispositions(body)
    lines, warnings = [], []
    for path, group, reasons in found.candidates:
        if group not in owns_trace.CANDIDATE_CLASSES:
            continue
        reason = disposition(dispositions, path)
        lines.append(f"  class {group} {path}: {reasons}"
                     + (f" (Trace: {reason})" if reason else ""))
        if reason:
            continue
        why = ("a `**Trace**:` line names it without its reason" if reason == ""
               else "no `**Trace**:` line names it")
        warnings.append(
            f"Warning: #{number}: {path} (class {group}: {reasons}) is outside its "
            f"`**Owns**:` line and {why}: widen the line, or add `- **Trace**: `{path}`: <why it "
            f"stays out>` to its `## Plan note` ({OWNERSHIP_RULE})")
    if lines:
        lines.insert(0, f"Owns trace of #{number}: {len(lines)} candidate(s) in classes 1 to 3 "
                        f"(`python3 scripts/owns_trace.py --issue {number}` lists class 4)")
        lines.extend(f"  {note}" for note in found.notes if "--max-files" in note)
    return lines, warnings


def every_kind_warnings(number, body):
    """A warning when a criterion of the ticket covers every caller, copy or reader and its
    `## Plan note` has no `**Values**:` line for the trace to search (#1580)."""
    if plan_values(body) is not None:
        return []
    for line in section(body, "Acceptance Criteria") or ():
        found = EVERY_KIND.search(line)
        if found:
            return [f"Warning: #{number}: a criterion says {found.group(0)!r}, but its "
                    "`## Plan note` has no `**Values**:` line: list the backticked values or "
                    "identifiers the ticket changes, so the Owns trace finds their copies "
                    f"({OWNERSHIP_RULE})"]
    return []


def leftovers():
    """The problems `scripts/agents_clean.py --check` reports for the current repository."""
    try:
        result = subprocess.run([sys.executable, str(AGENTS_CLEAN), "--check"],
                                capture_output=True, text=True, errors="backslashreplace",
                                timeout=CLEAN_TIMEOUT, check=False)
    except (OSError, subprocess.TimeoutExpired) as error:
        return [f"`scripts/agents_clean.py --check` could not run: {error}"]
    found = [f"leftover of agent work: {line[len(LEFTOVER):]}"
             for line in result.stdout.splitlines() if line.startswith(LEFTOVER)]
    if result.returncode == 0:
        return []
    if result.returncode == 1 and found:
        return found
    detail = (result.stderr or result.stdout).strip().splitlines()
    return [f"`scripts/agents_clean.py --check` failed with exit {result.returncode}: "
            f"{detail[-1] if detail else 'no output'}"]


def preflight(sprint_number):
    """Print the result of the preflight of `sprint_number`; return its exit status."""
    config = load_config()
    mode = config.get("delivery_mode") or "supervised"
    delegated = mode == "delegated"
    limit = config.get("max_parallel_implementers", DEFAULT_PARALLEL)
    problems = []
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
        problems.append(f"max_parallel_implementers in .agents/config.json is {limit!r}, not a "
                        "positive integer")
        limit = None

    try:
        repo = repository()
        base = f"repos/{repo}/issues"
        sprint = gh_json("api", f"{base}/{sprint_number}")
        pages = gh_json("api", "--paginate", "--slurp", f"{base}/{sprint_number}/sub_issues")
    except GhError as error:
        print(f"Error: sprint #{sprint_number}: {error}", file=sys.stderr)
        return 1

    if SPRINT not in labels(sprint):
        problems.append(f"sprint #{sprint_number} lacks the `{SPRINT}` label "
                        "(`agile-workflow` Section 3, `project_sync.py`)")
    if delegated and PROPOSED in labels(sprint):
        problems.append(f"sprint #{sprint_number} is still labelled `{PROPOSED}`: in delegated "
                        "mode the maintainer removes it to approve the scope "
                        "(`agent-delivery` Section 1)")
    body = sprint.get("body") or ""
    patch = not SPRINT_LINE.search(body)
    found, total = capacity(body, limit)
    problems.extend(found)

    subs = [item for page in pages for item in page]
    open_numbers = [item["number"] for item in subs
                    if (item.get("state") or "open").lower() == "open"]
    if not open_numbers:
        problems.append(f"sprint #{sprint_number} has no open ticket sub-issue: link them with "
                        "scripts/sprint_issues.py")
    linked = {item["number"] for item in subs}
    listed = listed_issues(body)
    problems.extend(unlinked_problems(base, sprint_number, listed, linked))
    waves = ticket_waves(body)
    owned, bodies = {}, {}
    warnings = []
    notes = []
    milestone = sprint.get("milestone")
    if milestone:
        try:
            warnings.extend(unlisted_warnings(base, sprint_number, body, milestone, listed,
                                              linked))
        except GhError as error:
            problems.append(f"the open issues of milestone {milestone_name(milestone)}: {error}")
    warnings.extend(row_phase_warnings(body))
    if milestone:
        warnings.extend(capacity_warnings(base, sprint_number, body, milestone, total, listed,
                                          linked))
    fetched = []
    for number in open_numbers:
        try:
            ticket = gh_json("api", f"{base}/{number}")
        except GhError as error:
            problems.append(f"#{number}: {error}")
            continue
        fetched.append(ticket)
        problems.extend(ticket_problems(ticket, patch, delegated))
        if milestone:
            found, warned, noted = resolved_findings(ticket, base, repo, sprint_number, milestone)
            problems.extend(found)
            warnings.extend(warned)
            notes.extend(noted)
        ticket_body = ticket.get("body") or ""
        if ticket_kind(ticket_line_branch(ticket_body)) is not None and not owns_problem(
                ticket_body):
            owned[number] = own_items(ticket_body)
            bodies[number] = ticket_body
    shared_paths = load_shared_paths(config)
    overlap_errors, overlap_warnings = wave_overlap_problems(owned, waves, shared_paths)
    problems.extend(overlap_errors)
    warnings.extend(overlap_warnings)
    warnings.extend(hotspot_warnings(owned, waves, shared_paths))
    root, unrooted = trace_root() if bodies else (None, None)
    warnings.extend([unrooted] if unrooted else [])
    for number, ticket_body in bodies.items():
        if root:
            lines, warned = trace_findings(number, ticket_body, root)
            notes.extend(lines)
            warnings.extend(warned)
        warnings.extend(every_kind_warnings(number, ticket_body))
    problems.extend(unlisted_sub_issue_problems(sprint_number, body, fetched, patch))
    problems.extend(leftovers())
    warnings.extend(earlier_heads_warnings(base, body, config.get("remote_cleanup")))

    for text in notes:
        print(text)
    for text in warnings:
        print(text, file=sys.stderr)
    for problem in problems:
        print(f"Error: {problem}", file=sys.stderr)
    if problems:
        print(f"Preflight of sprint #{sprint_number} failed: {len(problems)} problem(s); fix "
              "them before cutting the sprint branch or dispatching a ticket.", file=sys.stderr)
        return 1
    print(f"Preflight of sprint #{sprint_number} passed ({mode} mode): {len(open_numbers)} open "
          f"ticket(s), {shown(total)} phases.")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("sprint", type=positive, help="the sprint issue number")
    args = parser.parse_args(argv)
    try:
        return preflight(args.sprint)
    except GhError as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
