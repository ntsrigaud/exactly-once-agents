#!/usr/bin/env python3
"""Sprint integration preflight and verification for the Integrator role.

Before `gh pr create` on a sprint branch, the Integrator runs:

  python3 scripts/sprint_integrate.py --preflight --base <base> --title "<title>" \\
      --body-file <path>

It checks the planned sprint PR title (a listed scope from `git_scopes`, never `sprint-<N>`),
the draft body (`pr_body_sections`, the `- **Goal / Problem**:` and `- **Issue Reference**:`
bullets of `## Context & Motivation`), the retrospective record (below), first-parent commit
scopes since the merge base with <base>, and `scripts/pr_checks.py --local` on the same inputs,
with the sprint branch as its `--head` (#1337, #1495): `--head <sprint branch>` when given (any
other branch fails), else the checked-out branch when it is a sprint branch, else the single
`origin/feat/sprint-*` ref at HEAD, as on an Integrator's detached tip or `worktree-agent-<id>`
branch. When the checkout names no sprint branch, it needs exactly one such ref at HEAD: with
any other count it fails, naming `--head <sprint branch>`.

It also fails when the sprint tip (HEAD) does not merge cleanly into <base>, naming each
conflicting file (#1418): `git merge-tree --write-tree <base> HEAD`, which writes only objects,
never a ref, the index, or the work tree. Such a sprint PR would open DIRTY, and GitHub would run
none of its pull_request checks. Fetch <base> first, or pass `origin/<base>`.

Ticket PRs never edit `CHANGELOG.md`, so a sprint tip can merge cleanly while the changelog
commit on top of it conflicts. On that local `docs/sprint-<N>-changelog` commit, before it is
pushed, the Integrator runs the same check alone, with no PR body:

  python3 scripts/sprint_integrate.py --conflicts --base <base> [--rev <rev>]

It prints a `CONFLICT:` line naming each file and the route (`git-orchestration` Section 6) and
exits 1, or prints PASSED; it exits 2 when <base> has no merge base with <rev> (default HEAD),
and 3 when `git merge-tree --write-tree` cannot run (a git before 2.38 exits 129).

The retrospective record (#956, `agile-workflow` Section 5): the body needs a `## Retrospective`
section with text and a `## Follow-ups` section. Each top-level list item of `## Follow-ups` has a
disposition: its text starts with the issue it was filed as (`#<n>`), it holds an issue URL of
this repository (`https://github.com/<owner>/<repo>/issues/<n>`, `<owner>/<repo>` being the
`origin` remote's, read with `pr_checks.issue_references`; #1153), or it includes
`dropped: <reason>`. A reason on the next line, indented or not, still belongs to the item, and
so does a sub-item, a list item indented to the item's content column or further (2 under `- `,
the marker's width plus one under `1. `; #1153): it needs no disposition of its own and never
settles or proposes the item, so a `#<n>`, an issue URL, `dropped:`, or `proposed:` in a
sub-item, or on a line after it, does not count. A list item indented less is an item of its
own. A `#<n>` that only names a pull request, an issue URL of another repository or under
another path, and a `#<n>`, URL, or `dropped:` inside a code span, is not a disposition. A section whose text starts with `None` passes. A
missing section fails, with the line to add. An item that includes `proposed: <reason>` instead,
outside a code span, is a follow-up the Lead proposes and the maintainer decides (#1508): it
passes, and `--preflight` and `--verify` print an `AWAITING THE MAINTAINER:` line naming it,
its sub-items included.

The acceptance table (#1170, `agent-delivery` Section 14): each row of a table whose header has a
`Criterion...` and a `Status` column must name an `AC<n>` id of a ticket of the sprint, the
sub-issues of the issues the body references, their ids read with `scripts/lib/acceptance.py`.
A row names its ticket before the id (`#<issue> AC<n>` or `<N>.<M> AC<n>`), or under a heading
that names it; with neither, any ticket may own the id. A row naming no id, an id its ticket
lacks, or a ticket outside the sprint fails, naming the row and the id. A PARTIAL row fails, naming
it, unless it names a `#<issue>` follow-up other than its own ticket, outside a code span. Rows
are read through the wide `fences.unfenced_lines`, since a row only refuses; the follow-up counts
only on a line `fences.strict_lines` keeps, so a row GitHub hides never satisfies the check. The
sub-issues are read with `gh` only when the body holds such a row.

After the sprint PR is open, the Integrator runs:

  python3 scripts/sprint_integrate.py --verify <pr-number> [--timeout N] [--interval N]

It first reads the PR body and fails at once, naming each problem, when it lacks the
retrospective record or its acceptance table fails the check above. It then polls with
`scripts/pr_wait.py` and refuses to finish while PR
Hygiene, Project Sync, or the push Universal Quality Gate on the PR's head are not all
successful, so a green sprint tip alone never counts as ready. Project Sync is required only when the optional project board sync
component is installed: when the repository's default branch holds
`.github/workflows/project-sync.yml` (or the template's own `template-project-sync.yml`), read
through the GitHub contents API, which serves the default branch. When neither exists (HTTP 404)
it skips Project Sync and says so; when it cannot tell, it requires the check.

Project Sync is judged on the PR's head when the head reports it, else by the PR's latest Project
Sync run, on whatever head it ran (#1430): the newest `pull_request_target` run of either
workflow on the PR's head branch, a cancelled run (replaced in the workflow's queue) skipped. The
workflow runs on PR events but never on a push, and the board sync does not test the code, so a
head pushed after that run passes on it, and the PASSED line names the head it ran on. A failed
latest run fails, naming the run. With no run for the PR at all and every other required check
passed, it exits 4 at once: no run will come until a PR event fires one.

A sprint PR whose merge state is DIRTY conflicts with its base: GitHub runs none of its
pull_request checks, so PR Hygiene never comes. `--verify` then exits 1 at once with a `CONFLICT:`
line that names the route to resolve it (#1418, `git-orchestration` Section 6).

Exit codes: 0 passed; 1 a check failed or the PR conflicts with its base; 2 usage, a timeout,
or a moved head; 3 `gh` or git could not be read; 4 the project board sync is installed but no
Project Sync run exists for the PR.
"""
import argparse
import json
import re
import subprocess
import sys
from collections import namedtuple
from pathlib import Path
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parent))
import pr_checks  # noqa: E402
import pr_wait  # noqa: E402
from lib import acceptance  # noqa: E402
from lib.branches import SPRINT_BRANCH, TICKET_ID, ticket_line_branch  # noqa: E402
from lib.fences import strict_lines, unfenced_lines  # noqa: E402

CONFIG = Path(__file__).resolve().parents[1] / ".agents" / "config.json"
PR_CHECKS = Path(__file__).resolve().parent / "pr_checks.py"
SPRINT_SCOPE = re.compile(r"^sprint-\d", re.IGNORECASE)
ISSUE_REF_BULLET = re.compile(r"^\s*[-*+]\s+\*\*Issue Reference\*\*")
CONTEXT = pr_checks.GOAL_SECTION
RETROSPECTIVE = "Retrospective"
FOLLOW_UPS = "Follow-ups"
LIST_ITEM = re.compile(r"^ {0,3}(?:[-*+]|\d+[.)])[ \t]+")
# A list item at any indent: its leading spaces and its marker (#1153).
LIST_MARKER = re.compile(r"^( *)([-*+]|\d+[.)])[ \t]+")
ISSUE_START = re.compile(r"#\d+\b")
# A candidate issue URL; `issue_url_of` keeps one that names an issue of this repository.
ISSUE_URL = re.compile(r"https?://[^\s<>()\[\]`]+/issues/[0-9]+(?![0-9A-Za-z_])")
DROPPED = re.compile(r"\bdropped:[ \t]*\S", re.IGNORECASE)
PROPOSED = re.compile(r"\bproposed:[ \t]*\S", re.IGNORECASE)
AWAITING = "AWAITING THE MAINTAINER"
NONE = re.compile(r"^None\b", re.IGNORECASE)
PROJECT_SYNC = "Project Sync"
REQUIRED_CHECKS = ("PR Hygiene", PROJECT_SYNC, pr_wait.GATE_JOB)
# The workflows that report Project Sync: the component `scripts/install.sh --with-project-sync`
# installs, and the template repository's own. Both run from the default branch
# (`pull_request_target`, `schedule`), so the default branch decides whether the check comes.
PROJECT_SYNC_WORKFLOWS = (".github/workflows/project-sync.yml",
                          ".github/workflows/template-project-sync.yml")
SYNC_EVENT = "pull_request_target"
SYNC_RUNS_PAGE = 20
SYNC_PASSED = {"success", "neutral", "skipped"}
NO_SYNC_RUN = 4
NOT_FOUND = "(HTTP 404)"
ORIGIN_SPRINT_REFS = "refs/remotes/origin/feat/sprint-*"
HEAD_HINT = "pass --head <sprint branch>"
CONFLICT_ROUTE = ("Route: the Lead asks the maintainer to merge the base into the sprint branch "
                  "through a chore/sprint-<N>-sync-<base> PR (`git-orchestration` Section 6).")
# The acceptance table (#1170): a Markdown table whose header has a `Criterion...` and a
# `Status` column (`agent-delivery` Section 14, The sprint acceptance review).
CRITERION_ID = re.compile(r"\bAC([1-9]\d*)\b", re.ASCII)
ROW_ISSUE = re.compile(r"#([1-9]\d*)\b", re.ASCII)
ROW_TICKET = re.compile(r"(?<![\w.])(\d+[a-z]?\.\d+[a-z]?)(?![\w.])", re.ASCII)
TABLE_DELIMITER = re.compile(r"^[ \t]*\|?[ \t]*:?-+:?[ \t]*(?:\|[ \t]*:?-+:?[ \t]*)*\|?[ \t]*$")
CELL_SPLIT = re.compile(r"(?<!\\)\|")
SUB_ISSUES_PAGE = 100
PARTIAL = "PARTIAL"
AcceptanceRow = namedtuple("AcceptanceRow", "line criterion status heading")
Ticket = namedtuple("Ticket", "number name ids")


class UsageError(Exception):
    pass


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise UsageError(message)


def read_body(path):
    try:
        return Path(path).read_text(encoding="utf-8")
    except OSError as error:
        raise UsageError(f"cannot read --body-file {path!r}: {error}") from error


def sprint_title_problems(title, scopes):
    problems = list(pr_checks.title_problems(title))
    match = pr_checks.SCOPE.match(title or "")
    scope = match.group(1) if match else None
    if scope and SPRINT_SCOPE.match(scope):
        problems.append(
            f"PR title {title!r} uses sprint-<N> as the scope; name a listed scope from "
            "git_scopes and put the sprint number in the summary (for example "
            "`feat(template): Sprint 68 summary`), never `feat(sprint-68):`")
    elif title and pr_checks.scope_problems([title], scopes):
        allowed = ", ".join(scopes or [])
        problems.append(
            f"PR title {title!r} uses a scope that is not in git_scopes (.agents/config.json). "
            + pr_checks.SCOPE_HINT.format(allowed=allowed))
    return problems


def section_lines(body, name):
    """The "text" lines (`pr_checks.fenced_lines`) under the first `## <name>` heading on a
    "text" line, up to the next `##` heading GitHub may show (a line in `pr_checks.SHOWN`), so
    what GitHub shows under that heading does not count for the section (#1503); None when the
    body has no such heading."""
    section = None
    for line, kind in pr_checks.fenced_lines(body):
        if kind not in pr_checks.SHOWN:
            continue
        match = pr_checks.BODY_HEADING.match(line)
        if match and len(match.group(1)) == 2:
            if section is not None:
                break
            if kind == "text" and (match.group(2) or "").strip().startswith(name):
                section = []
            continue
        if section is not None and kind == "text":
            section.append(line)
    return section


def context_section_lines(body):
    return section_lines(body, CONTEXT) or []


def _backtick_run(text, index):
    end = index
    while end < len(text) and text[end] == "`":
        end += 1
    return end


def without_code_spans(text):
    """`text` with inline code spans removed.

    A span is a backtick run and the next run of the same length. An unmatched run stays, so a
    stray backtick cannot hide a disposition that follows it."""
    parts = []
    index = 0
    length = len(text)
    while index < length:
        if text[index] != "`":
            parts.append(text[index])
            index += 1
            continue
        run_end = _backtick_run(text, index)
        opener = run_end - index
        search = run_end
        close = None
        while search < length:
            if text[search] != "`":
                search += 1
                continue
            close_end = _backtick_run(text, search)
            if close_end - search == opener:
                close = close_end
                break
            search = close_end
        if close is None:
            parts.append(text[index:run_end])
            index = run_end
        else:
            index = close
    return "".join(parts)


def follow_up_items(lines):
    """The top-level list items of `lines`, each an `(item, own)` pair: `item` is the item with
    its continuation lines and sub-items joined to it, `own` the same without its sub-items.

    A continuation is a non-blank line that follows the item with no blank line between them
    and is not a top-level list item. Indented and unindented lines both join: a wrapped bullet
    is not indented, so `dropped: <reason>` on the next line still belongs to the item. A list
    item indented to the open item's content column or further is a sub-item, as GitHub shows
    it, and joins `item` (#1153): the column is 2 under `- `, and the marker's width plus one
    under `1. ` or `10. `. A list item indented less starts an item of its own. A sub-item, and
    every line after it up to the next item or blank line, stays out of `own`."""
    items = []
    column = None
    in_sub_item = False
    for line in lines:
        marker = LIST_MARKER.match(line)
        indent = len(marker.group(1)) if marker else 0
        if marker and column is not None and indent >= column:
            items[-1][0] += " " + line.strip()
            in_sub_item = True
        elif LIST_ITEM.match(line):
            items.append([line.strip(), line.strip()])
            column = indent + len(marker.group(2)) + 1
            in_sub_item = False
        elif not line.strip():
            column = None
        elif column is not None:
            items[-1][0] += " " + line.strip()
            if not in_sub_item:
                items[-1][1] += " " + line.strip()
    return [tuple(item) for item in items]


def issue_url_of(text, repository):
    """True when `text` holds an issue URL of `repository` (`<owner>/<repo>`, or None when the
    checkout's `origin` is not on GitHub, so no URL counts), read with
    `pr_checks.issue_references`, the shared reference parser (#1153)."""
    return any(pr_checks.issue_references(f"Refs {found.group(0)}", repository)
               for found in ISSUE_URL.finditer(text))


def follow_up_settled(item, repository):
    """True when `item`, an item's own text without its sub-items (`follow_up_items`), starts
    with `#<n>`, holds an issue URL of `repository` (`issue_url_of`), or includes
    `dropped: <reason>`. Inline code spans do not count."""
    plain = without_code_spans(item)
    content = LIST_ITEM.sub("", plain, count=1).lstrip()
    return bool(ISSUE_START.match(content) or issue_url_of(plain, repository)
                or DROPPED.search(plain))


def follow_up_proposed(item, repository):
    """True when `item` is not settled (`follow_up_settled`) and includes
    `proposed: <reason>` outside a code span: the Lead proposes it and the maintainer decides
    (#1508)."""
    return (not follow_up_settled(item, repository)
            and bool(PROPOSED.search(without_code_spans(item))))


def follow_up_disposition(item, repository):
    """True when `item` is settled (`follow_up_settled`) or proposed (`follow_up_proposed`)."""
    return follow_up_settled(item, repository) or follow_up_proposed(item, repository)


def proposed_follow_ups(body, repository):
    """The `## Follow-ups` items of `body` that await the maintainer (`follow_up_proposed`)."""
    follow_ups = section_lines(body, FOLLOW_UPS) or []
    return [item for item, own in follow_up_items(follow_ups)
            if follow_up_proposed(own, repository)]


def awaiting_lines(body, repository):
    """One `AWAITING THE MAINTAINER:` line per proposed follow-up of `body`, without its list
    marker."""
    return [f"{AWAITING}: {LIST_ITEM.sub('', item, count=1)}"
            for item in proposed_follow_ups(body, repository)]


def retrospective_problems(body, repository):
    """What the sprint PR body lacks of its retrospective record (#956).

    It needs a `## Retrospective` section with text, and a `## Follow-ups` section that says
    `None` or lists items that each have a disposition (`follow_up_disposition`); `repository`
    is this repository (`pr_checks.origin_repository`), the one whose issue URLs count."""
    problems = []
    retrospective = section_lines(body, RETROSPECTIVE)
    if retrospective is None or not any(line.strip() for line in retrospective):
        problems.append(
            f"the sprint PR body has no `## {RETROSPECTIVE}` section with text: record what "
            "went well, what did not, and what changes (`agile-workflow` Section 5)")
    follow_ups = section_lines(body, FOLLOW_UPS)
    if follow_ups is None:
        problems.append(
            f"the sprint PR body has no `## {FOLLOW_UPS}` section: list each follow-up from the "
            "sprint's verdicts and reports with its issue (`#<n>` at the start of the item, or "
            "an issue URL of this repository), `dropped: <reason>`, or `proposed: <reason>` "
            "while the maintainer decides, or write `None` (`agile-workflow` Section 5)")
        return problems
    items = follow_up_items(follow_ups)
    text = [line.strip() for line in follow_ups if line.strip()]
    if not items:
        if not (text and NONE.match(text[0])):
            problems.append(f"the `## {FOLLOW_UPS}` section lists no item; write `None` when "
                            "the sprint has no follow-up")
        return problems
    if len(items) == 1 and NONE.match(LIST_ITEM.sub("", items[0][0])):
        return problems
    for item, own in items:
        if not follow_up_disposition(own, repository):
            problems.append(
                f"the `## {FOLLOW_UPS}` item has no disposition: start it with `#<n>`, name an "
                f"issue URL of this repository, or add `dropped: <reason>`, or "
                f"`proposed: <reason>` while the maintainer decides (a `#<n>` that only names a "
                f"PR, or one in a code span, does not count): {item}")
    return problems


def body_bullet_problems(body, sections):
    problems = list(pr_checks.body_structure_problems(body, sections))
    section = context_section_lines(body)
    if section and not any(ISSUE_REF_BULLET.match(line) for line in section):
        problems.append(
            f"the `## {CONTEXT}` section has no `- **Issue Reference**:` bullet naming the "
            "sprint issue (`Closes #<n>` or `Refs #<n>`)")
    return problems


def table_cells(line):
    """The cells of a Markdown table row, without the outer pipes; `\\|` stays in its cell."""
    text = line.strip()
    if text.startswith("|"):
        text = text[1:]
    if text.endswith("|") and not text.endswith("\\|"):
        text = text[:-1]
    return [cell.strip() for cell in CELL_SPLIT.split(text)]


def header_columns(line):
    """The `Criterion...` and `Status` column indexes of a table header, or None."""
    names = [cell.strip("* ").lower() for cell in table_cells(line)]
    criterion = next((at for at, name in enumerate(names) if name.startswith("criterion")), None)
    status = next((at for at, name in enumerate(names) if name == "status"), None)
    return None if criterion is None or status is None else (criterion, status)


def acceptance_rows(body):
    """Each row of every acceptance table of `body`, with the last heading above it (#1170).

    The rows are read through the wide `fences.unfenced_lines`: these rows only refuse, so a row
    GitHub may show is judged, and only a table inside fenced code GitHub surely shows as code
    is no table. A table runs from its header and delimiter rows over every following non-blank
    line holding a pipe, as GitHub renders it."""
    lines = unfenced_lines(body)
    rows, columns, heading, at = [], None, "", 0
    while at < len(lines):
        line = lines[at]
        at += 1
        if columns is not None:
            if line.strip() and CELL_SPLIT.search(line):
                cells = table_cells(line)
                criterion, status = (cells[index] if index < len(cells) else ""
                                     for index in columns)
                rows.append(AcceptanceRow(line.strip(), criterion, status, heading))
                continue
            columns = None
        match = acceptance.HEADING.match(line)
        if match:
            heading = match.group(2)
            continue
        if CELL_SPLIT.search(line) and at < len(lines) and TABLE_DELIMITER.match(lines[at]):
            columns = header_columns(line)
            if columns is not None:
                at += 1
    return rows


def sprint_tickets(body, repository):
    """The tickets of the sprint issues `body` names: each sub-issue's number, its ticket number
    `<N>.<M>` (from its `**Ticket branch**:` line, or None), and its `AC<n>` ids, read with
    `scripts/lib/acceptance.py`."""
    tickets = {}
    for sprint in pr_checks.issue_references(body, repository):
        listed = json.loads(pr_wait.gh(
            "api", f"repos/{{owner}}/{{repo}}/issues/{sprint}/sub_issues"
                   f"?per_page={SUB_ISSUES_PAGE}"))
        for issue in listed:
            text = issue.get("body") or ""
            branch = TICKET_ID.match(ticket_line_branch(text) or "")
            name = branch.group(1) + branch.group(2) if branch else None
            tickets[issue["number"]] = Ticket(issue["number"], name,
                                              {found.id for found in acceptance.parse(text)})
    return list(tickets.values())


def row_reference(text):
    """The first ticket `text` names, as `#<n>` or `<N>.<M>`, or None."""
    found = [match for match in (ROW_ISSUE.search(text), ROW_TICKET.search(text)) if match]
    if not found:
        return None
    first = min(found, key=lambda match: match.start())
    return ("issue", int(first.group(1))) if first.re is ROW_ISSUE else ("ticket", first.group(1))


def row_owners(row, tickets):
    """The tickets that own the row's criterion id, and a problem, one of them None.

    The row's ticket is the first `#<n>` or `<N>.<M>` before the id in its criterion cell, else
    the one the heading above the table names; with neither, any ticket of the sprint may own
    the id."""
    shown = f"the acceptance table row {row.criterion!r}"
    found = CRITERION_ID.search(row.criterion)
    if not found:
        return None, (f"{shown} names no `AC<n>` criterion id: start its criterion cell with the "
                      "ticket and the id (`#<issue> AC<n>` or `<N>.<M> AC<n>`)")
    name = f"AC{found.group(1)}"
    reference = row_reference(row.criterion[:found.start()]) or row_reference(row.heading)
    if reference is None:
        owners = [ticket for ticket in tickets if name in ticket.ids]
        if not owners:
            return None, (f"{shown} names {name}, which is not an `AC<n>` id of any ticket of "
                          "the sprint")
        return owners, None
    kind, value = reference
    label = f"#{value}" if kind == "issue" else value
    ticket = next((ticket for ticket in tickets
                   if (ticket.number if kind == "issue" else ticket.name) == value), None)
    if ticket is None:
        listed = ", ".join(f"#{t.number}" + (f" ({t.name})" if t.name else "") for t in tickets)
        return None, (f"{shown} names {name} of {label}, which is not a ticket of the sprint "
                      f"(its tickets: {listed or 'none listed'})")
    if name not in ticket.ids:
        ids = ", ".join(sorted(ticket.ids, key=lambda id_: int(id_[2:]))) or "none"
        return None, (f"{shown} names {name}, which is not an `AC<n>` id of ticket {label} "
                      f"(its ids: {ids})")
    return [ticket], None


def read_sprint_tickets(body):
    return sprint_tickets(body, pr_checks.origin_repository())


def acceptance_table_problems(body, read_tickets):
    """What the acceptance table of `body` gets wrong (#1170); `read_tickets(body)` lists the
    sprint's tickets and runs only when the body holds a table row. A PARTIAL row needs a
    `#<issue>` follow-up other than its own ticket, outside a code span, on a line
    `fences.strict_lines` keeps: a follow-up GitHub may hide does not count."""
    rows = acceptance_rows(body)
    if not rows:
        return []
    tickets = read_tickets(body)
    shown = {line.strip() for line in strict_lines(body)}
    problems = []
    for row in rows:
        owners, problem = row_owners(row, tickets)
        if problem:
            problems.append(problem)
        if row.status.strip("* ").upper() == PARTIAL:
            own = {ticket.number for ticket in owners or ()}
            reference = ROW_ISSUE.search(row.criterion)
            if reference and owners is None:
                own.add(int(reference.group(1)))
            named = {int(number) for number in ROW_ISSUE.findall(without_code_spans(row.line))}
            if row.line not in shown or not named - own:
                problems.append(
                    f"the acceptance table row {row.criterion!r} is {PARTIAL} and names no "
                    "`#<issue>` follow-up: name the issue that finishes the criterion in the "
                    "row (`agent-delivery` Section 14), outside a code span, on a line GitHub "
                    "shows")
    return problems


def first_parent_scope_problems(base, scopes):
    fork = pr_checks.merge_base(base)
    if fork is None:
        return [f"'{base}' has no merge base with HEAD; pass the branch the PR will target"]
    head = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True,
                          check=True).stdout.strip()
    base_ref = re.sub(r"^(refs/heads/|refs/remotes/[^/]+/|origin/)", "", base)
    first_parent = base_ref in pr_checks.AGGREGATE_BASES
    own = [tuple(line.split("\t", 1)) for line in
           pr_checks.git_log("%H%x09%s", fork, head,
                             *(("--first-parent",) if first_parent else ()),
                             "--no-merges").splitlines()]
    allowed = ", ".join(scopes or [])
    problems = []
    for sha, subject in own:
        if pr_checks.repeats_type(subject):
            problems.append(f"{sha[:12]}: {subject} repeats its type as the scope")
        elif pr_checks.scope_problems([subject], scopes):
            problems.append(f"{sha[:12]}: {subject}")
    if problems:
        return ["Commit subjects on the first-parent line use a scope that is not in git_scopes "
                f"(.agents/config.json). {pr_checks.SCOPE_HINT.format(allowed=allowed)}:\n"
                + "\n".join(problems)]
    return []


def merge_tree_conflicts(base, rev="HEAD"):
    """The files where merging `rev` into `base` conflicts, and an error, one of them None
    (#1418). `git merge-tree --write-tree` writes only objects, never a ref, the index, or the
    work tree, so the check changes nothing a checkout sees. Any exit but 0 (clean) or 1
    (conflicts), such as 129 from a git before 2.38, is an error."""
    result = subprocess.run(["git", "merge-tree", "--write-tree", "--name-only", "--no-messages",
                             "-z", base, rev], capture_output=True, text=True, check=False)
    if result.returncode not in (0, 1):
        return None, (f"could not merge {rev} with {base} (`git merge-tree` exited "
                      f"{result.returncode}): {result.stderr.strip()}")
    if result.returncode == 0:
        return [], None
    return list(dict.fromkeys(field for field in result.stdout.split("\0")[1:] if field)), None


def conflict_message(subject, base, rev, files):
    """One line naming the conflicting files and the one route (`git-orchestration` Section 6)."""
    base_ref = re.sub(r"^(refs/heads/|refs/remotes/[^/]+/|origin/)", "", base)
    return (f"{subject} conflicts with {base} in {len(files)} file(s): {', '.join(files)} "
            f"(`git merge-tree --write-tree {base} {rev}`), so the sprint PR would open DIRTY "
            f"and run no PR Hygiene. The Lead asks the maintainer to merge {base_ref} into the "
            f"sprint branch through a chore/sprint-<N>-sync-{base_ref} PR "
            f"(`git-orchestration` Section 6)")


def base_conflict_problems(base):
    """The files where merging HEAD, the sprint tip, into `base` conflicts, as one problem, or
    none (#1418). A base with no merge base is left to `first_parent_scope_problems`, which
    names it."""
    if pr_checks.merge_base(base) is None:
        return []
    files, error = merge_tree_conflicts(base)
    if error:
        return [error]
    return [conflict_message("the sprint branch", base, "HEAD", files)] if files else []


def run_pr_checks(base, title, body_path, head):
    """`pr_checks.py --local` on the draft, with `head`, the sprint branch, as the PR's head:
    a detached HEAD names no branch, so the rows judged by head and base would not see a
    sprint PR (#1337)."""
    command = [sys.executable, str(PR_CHECKS), "--local", base, "--head", head, "--title",
               title, "--body-file", str(body_path)]
    result = subprocess.run(command, capture_output=True, text=True, check=False)
    for line in (result.stdout + result.stderr).splitlines():
        print(line)
    return result.returncode


def preflight_failures(base, title, body, config_path=CONFIG):
    failures = []
    try:
        scopes = pr_checks.allowed_scopes(config_path)
    except ValueError as error:
        failures.append(str(error))
        scopes = None
    try:
        sections = pr_checks.body_sections(config_path)
    except ValueError as error:
        failures.append(str(error))
        sections = []
    failures.extend(sprint_title_problems(title, scopes))
    if sections is not None:
        failures.extend(body_bullet_problems(body, sections))
    repository = pr_checks.origin_repository()
    failures.extend(retrospective_problems(body, repository))
    if not pr_checks.issue_references(body, repository):
        failures.append("The PR body names no issue: add `Closes #<issue>` or "
                        "`Refs #<issue>` in the Issue Reference bullet.")
    failures.extend(first_parent_scope_problems(base, scopes))
    failures.extend(base_conflict_problems(base))
    return failures


def origin_sprint_branches():
    """The sprint branches whose `origin` ref points at HEAD, by name (`feat/sprint-<N>-...`)."""
    result = subprocess.run(
        ["git", "for-each-ref", "--points-at", "HEAD", "--format=%(refname:lstrip=3)",
         ORIGIN_SPRINT_REFS], capture_output=True, text=True, check=True)
    return [name for name in result.stdout.split() if SPRINT_BRANCH.match(name)]


def sprint_head(given):
    """The sprint PR's head and a problem, one of them None (#1495).

    In order: `given` (`--head`) when it is a sprint branch, else a refusal; the checked-out
    branch when it is a sprint branch; the single `origin/feat/sprint-*` ref at HEAD, which an
    Integrator's detached tip or `worktree-agent-<id>` branch sits on; else a refusal."""
    if given is not None:
        if SPRINT_BRANCH.match(given):
            return given, None
        return None, (f"--head {given!r} is not a sprint branch (feat/sprint-<N>-<slug>): "
                      f"{HEAD_HINT}")
    branch = pr_checks.current_branch()
    if SPRINT_BRANCH.match(branch):
        return branch, None
    found = origin_sprint_branches()
    if len(found) == 1:
        return found[0], None
    where = f"branch {branch!r}" if branch else "a detached HEAD"
    refs = (f"{len(found)} origin sprint branches point at HEAD ({', '.join(found)})" if found
            else "no origin sprint branch points at HEAD")
    return None, (f"the sprint PR's head is unknown: {where} is not a sprint branch and {refs}: "
                  f"{HEAD_HINT}")


def cmd_preflight(args):
    body = read_body(args.body_file)
    failures = preflight_failures(args.base, args.title, body)
    try:
        failures.extend(acceptance_table_problems(body, read_sprint_tickets))
    except (pr_wait.GhError, ValueError, KeyError, TypeError) as error:
        print(f"Error: cannot read the sprint's tickets: {error}", file=sys.stderr)
        return 3
    try:
        head, problem = sprint_head(args.head)
    except (OSError, subprocess.CalledProcessError) as error:
        print(f"Error: cannot read the origin sprint branches: {error}", file=sys.stderr)
        return 3
    if problem:
        failures.append(problem)
    else:
        print(f"preflight: the sprint PR's head is {head}")
    for line in awaiting_lines(body, pr_checks.origin_repository()):
        print(line)
    if failures:
        for problem in failures:
            print(f"FAILED preflight: {problem}", file=sys.stderr)
        return 1
    return run_pr_checks(args.base, args.title, args.body_file, head)


def cmd_conflicts(args):
    """The merge-tree check alone, on `--rev` (default HEAD), with no PR body (#1418)."""
    fork = subprocess.run(["git", "merge-base", args.base, args.rev], capture_output=True,
                          text=True, check=False)
    if fork.returncode != 0:
        print(f"Error: '{args.base}' has no merge base with {args.rev}; pass the branch the "
              f"sprint PR will target", file=sys.stderr)
        return 2
    files, error = merge_tree_conflicts(args.base, args.rev)
    if error:
        print(f"Error: {error}", file=sys.stderr)
        return 3
    if files:
        print(f"CONFLICT: {conflict_message(args.rev, args.base, args.rev, files)}. Then the "
              f"Integrator writes the changelog commit again on the synced sprint tip.")
        return 1
    print(f"PASSED: {args.rev} merges cleanly into {args.base} "
          f"(`git merge-tree --write-tree {args.base} {args.rev}`)")
    return 0


def project_sync_installed():
    """Whether the default branch holds a workflow reporting Project Sync, and a note to print.

    Fails closed: any answer other than HTTP 404 for every workflow counts as installed."""
    unknown = []
    for path in PROJECT_SYNC_WORKFLOWS:
        try:
            pr_wait.gh("api", f"repos/{{owner}}/{{repo}}/contents/{path}", "--jq", ".path")
        except pr_wait.GhError as error:
            if NOT_FOUND in str(error):
                continue
            unknown.append(f"{path}: {error}")
            continue
        return True, None
    if unknown:
        return True, ("could not tell whether the project board sync is installed, so it is "
                      "required: " + "; ".join(unknown))
    return False, ("skipped Project Sync: the project board sync component is not installed "
                   f"(no {' or '.join(PROJECT_SYNC_WORKFLOWS)} on the default branch)")


def required_checks(sync_installed):
    if sync_installed:
        return REQUIRED_CHECKS
    return tuple(name for name in REQUIRED_CHECKS if name != PROJECT_SYNC)


def required_check_names(checks, runs, required_names=REQUIRED_CHECKS):
    passed, pending, failed = pr_wait.classify(checks, runs)
    named = set(passed)
    missing = []
    for required in required_names:
        if not any(required in name for name in named):
            missing.append(required)
    return passed, pending, failed, missing


def latest_sync_run(branch):
    """The PR's latest Project Sync run, on whatever head it ran, or None when it has none: the
    newest `pull_request_target` run of either Project Sync workflow on `branch`, the PR's head
    branch, skipping a cancelled run, which a newer run replaced in the workflow's queue. A
    workflow the default branch lacks (HTTP 404) has no runs."""
    found = []
    for path in PROJECT_SYNC_WORKFLOWS:
        workflow = path.rsplit("/", 1)[1]
        try:
            text = pr_wait.gh("api", f"repos/{{owner}}/{{repo}}/actions/workflows/{workflow}/runs"
                              f"?event={SYNC_EVENT}&branch={quote(branch, safe='')}"
                              f"&per_page={SYNC_RUNS_PAGE}")
        except pr_wait.GhError as error:
            if NOT_FOUND in str(error):
                continue
            raise
        for run in json.loads(text)["workflow_runs"]:
            if run.get("conclusion") != "cancelled":
                found.append(run)
                break
    return max(found, key=lambda run: run["created_at"], default=None)


def sync_run_outcome(run):
    """Whether a Project Sync workflow run passed, failed, or is pending."""
    if run.get("status") != "completed":
        return "pending"
    return "passed" if run.get("conclusion") in SYNC_PASSED else "failed"


def cmd_verify(args):
    deadline = pr_wait.time.monotonic() + args.timeout
    first, runs = None, {}
    repository = pr_checks.origin_repository()
    try:
        installed, note = project_sync_installed()
        required = required_checks(installed)
        if note:
            print(note, flush=True)
        while True:
            pr = json.loads(pr_wait.gh("pr", "view", args.verify, "--json",
                                       pr_wait.FIELDS + ",body,headRefName"))
            head, checks = pr["headRefOid"], pr.get("statusCheckRollup") or []
            if first is None:
                first = head
                problems = retrospective_problems(pr.get("body") or "", repository)
                if problems:
                    for problem in problems:
                        print(f"FAILED: {problem}")
                    print(f"FAILED: the body of PR #{args.verify} does not record the sprint "
                          "retrospective; edit it and run --verify again.")
                    return 1
                problems = acceptance_table_problems(pr.get("body") or "", read_sprint_tickets)
                if problems:
                    for problem in problems:
                        print(f"FAILED: {problem}")
                    print(f"FAILED: the acceptance table of PR #{args.verify} fails the checks "
                          "above; edit it and run --verify again.")
                    return 1
                for line in awaiting_lines(pr.get("body") or "", repository):
                    print(line, flush=True)
            elif head != first:
                print(f"HEAD MOVED: PR #{args.verify} moved from {first} to {head} during the wait; "
                      "review the new head.")
                return 2
            if pr.get("mergeStateStatus") == pr_wait.DIRTY:
                print(f"{pr_wait.conflict_line(args.verify, head)} {CONFLICT_ROUTE}")
                return 1
            if {pr_wait.actions_run(check) for check in checks} - {None} - runs.keys():
                runs = pr_wait.head_runs(head)
            passed, pending, failed, missing = required_check_names(checks, runs, required)
            line = pr_wait.summary(head, passed, pending, failed)
            waiting = {name: "not passed yet" for name in missing}
            sync, state, sync_passed = None, "not read", None
            if PROJECT_SYNC in missing and not any(PROJECT_SYNC in name
                                                   for name in [*pending, *failed]):
                sync = latest_sync_run(pr["headRefName"])
                state = sync_run_outcome(sync) if sync else "no run"
                if state == "passed":
                    missing.remove(PROJECT_SYNC)
                    del waiting[PROJECT_SYNC]
                    sync_passed = (f"{PROJECT_SYNC} passed in run {sync['id']} on "
                                   f"{sync['head_sha']}, the PR's latest")
                    line += f"; {sync_passed}"
                elif state == "pending":
                    waiting[PROJECT_SYNC] = (f"run {sync['id']} on {sync['head_sha']} "
                                             f"{sync.get('status')}")
                elif state == "no run":
                    waiting[PROJECT_SYNC] = f"no run for PR #{args.verify} yet"
            if missing and not failed:
                pending = list(pending) + [f"{name}: {waiting[name]}" for name in missing]
                line += f"; required pending: {', '.join(missing)}"
            print(line, flush=True)
            if failed:
                print(f"FAILED: {', '.join(failed)} on {head}.")
                return 1
            if state == "failed":
                print(f"FAILED: {PROJECT_SYNC} run {sync['id']} on {sync['head_sha']}, the latest "
                      f"for PR #{args.verify}, ended {sync.get('conclusion')}: "
                      f"{sync.get('html_url') or 'no URL'}.")
                return 1
            if state == "no run" and checks and missing == [PROJECT_SYNC] and len(pending) == 1:
                print(f"NO RUN: no Project Sync run exists for PR #{args.verify} on branch "
                      f"{pr['headRefName']}, and its workflow runs only on PR events, never on a "
                      "push: none will come until a PR event (an edit of its body) fires one.")
                return NO_SYNC_RUN
            if checks and not pending and not missing:
                passed_on = f"; {sync_passed}" if sync_passed else ""
                print(f"PASSED: sprint integration checks passed on {head} "
                      f"({', '.join(required)}){passed_on}.")
                return 0
            remaining = deadline - pr_wait.time.monotonic()
            if remaining <= 0:
                waiting = ", ".join(pending) or ", ".join(missing) or "no checks reported yet"
                print(f"TIMEOUT: still pending on {head} after {args.timeout} s: {waiting}.")
                return 2
            pr_wait.time.sleep(min(args.interval, remaining))
    except (pr_wait.GhError, pr_wait.UsageError, ValueError, KeyError, TypeError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 3


def main(argv=None):
    parser = Parser(description=__doc__.splitlines()[0])
    parser.add_argument("--preflight", action="store_true",
                        help="validate a planned sprint PR before gh pr create")
    parser.add_argument("--verify", metavar="PR", type=pr_wait.number,
                        help="check the retrospective record in the PR body, then wait until PR "
                        "Hygiene, the push gate, and Project Sync pass; Project Sync only when "
                        "the default branch holds its workflow, judged by the PR's latest run "
                        "when the head reports none")
    parser.add_argument("--conflicts", action="store_true",
                        help="only check that --rev merges cleanly into --base, read-only, "
                             "with no PR body: the Integrator's local changelog commit")
    parser.add_argument("--base", help="with --preflight or --conflicts: branch the sprint PR "
                                       "will target")
    parser.add_argument("--rev", default="HEAD",
                        help="with --conflicts: the commit to check (default HEAD)")
    parser.add_argument("--title", help="with --preflight: planned PR title")
    parser.add_argument("--body-file", type=Path, help="with --preflight: draft PR body")
    parser.add_argument("--head", metavar="BRANCH",
                        help="with --preflight: the sprint branch, the PR's head; default the "
                             "checked-out sprint branch, else the one origin/feat/sprint-* "
                             "ref at HEAD")
    parser.add_argument("--timeout", type=pr_wait.bounded(1, pr_wait.MAX_TIMEOUT),
                        default=pr_wait.DEFAULT_TIMEOUT)
    parser.add_argument("--interval", type=pr_wait.bounded(pr_wait.MIN_INTERVAL, None),
                        default=pr_wait.DEFAULT_INTERVAL)
    try:
        args = parser.parse_args(argv)
        modes = sum((args.preflight, args.verify is not None, args.conflicts))
        if modes != 1:
            parser.error("give exactly one of --preflight, --verify, or --conflicts")
        if args.preflight and not (args.base and args.title and args.body_file):
            parser.error("--preflight needs --base, --title, and --body-file")
        if args.conflicts and not args.base:
            parser.error("--conflicts needs --base")
    except UsageError as error:
        print(f"Error: {error}", file=sys.stderr)
        parser.print_usage(sys.stderr)
        return 2
    if args.preflight:
        return cmd_preflight(args)
    if args.conflicts:
        return cmd_conflicts(args)
    return cmd_verify(args)


if __name__ == "__main__":
    sys.exit(main())