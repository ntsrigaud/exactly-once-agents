#!/usr/bin/env python3
"""Keeps a GitHub project board in step with sprint and ticket work (template ADRs 0006, 0010).

A reconciler: every run reads the repository and the board, derives the Status each sprint and
ticket should have from GitHub state, and changes only what differs. Running it twice changes
nothing the second time, and a run after a missed event catches up.

Sprints are issues labelled `sprint`; their tickets are sub-issues. Statuses:

  Backlog      labelled `proposed`, or a sprint without tickets
  Ready        a sprint with tickets, or a ticket planned into one, with no work pushed
  In progress  its branch exists, a PR for it is a draft, or a `Refs #N` PR for it has merged
  In review    a PR for it is open (a ticket PR, or the sprint PR into `dev` or `proto/<name>`)
  Integrated   a ticket whose closing PR has merged (into its sprint branch, or `dev`) and
               no closing PR for it is open (an open `Refs #N` PR leaves it Integrated), or a
               sprint whose PR has merged into `proto/<name>` (prototype mode)
  Done         closed

`dev` below stands for the integration branch: `integration_branch` in `.agents/config.json`
(`dev` when the key is absent), or the repository's default branch when the key is absent and
there is no `dev`, as in a repository that merges its sprint PRs straight into `main` (#551;
template ADR 0010, amendment of 2026-11-09). A key that names a branch the repository does not
have stops the run: it is a typo or a branch not yet created, never a reason to change mode.
Where the integration branch is the default branch, whatever its name, the sprint PR into it is
also the release PR: it completes the release issue it names, as the release PR from `dev` does,
and a milestone still closes only once its release tag is on the default branch (template ADR
0033). A merged
sprint PR into any other branch, neither the integration branch nor `proto/<name>`, closes
nothing: the sprint keeps its Status and the run names the PR. The hotfix lane below needs a
`dev`; a repository with one branch ships a patch through a patch sprint.

A ticket's PRs are those whose body names it with a closing keyword (`Closes #N`, used on the
PR that completes it) or `Refs #N` (earlier PRs of a ticket that takes several), and the PR from
the branch on its `**Ticket branch**:` line. A PR that says `Refs #N` is partial even from the
ticket branch: only a closing keyword, or a ticket-branch PR without `Refs #N`, integrates the
ticket. Once a closing PR has merged, only an open closing PR takes the ticket back to In
review; an open `Refs #N` PR, such as a changelog PR, leaves it Integrated (template ADR 0018).
Sub-issues from other repositories are skipped. A sprint's PR is the one from the branch on its
`**Sprint branch**:` line into `dev`, or into a prototype branch `proto/<name>` (prototype mode,
template ADR 0008). GitHub acts on closing keywords only in PRs into the default branch, so
once the sprint PR has merged into `dev`, or its prototype branch has merged into `dev` at or after
the sprint PR merged into it, the sprint and its resolved tickets must be closed: `--close-merged`
does it (the workflow, after the maintainer's merge); otherwise the `gh issue close` commands are
printed. A resolved ticket is one a merged ticket PR into the sprint branch or `dev` closes; any
other open ticket, even one with a merged `Refs #N` PR, leaves the closing sprint for the backlog
(template ADR 0017): its sub-issue link is removed, it keeps its milestone, its Status becomes
Backlog, and the run names it (`#N moved to the backlog: ...`), before the sprint closes. Only
`--apply --close-merged` does it; otherwise the run prints it. A sprint whose merge times are
unknown is not closed, and the run says why. Where the integration branch is the default branch,
GitHub closes the sprint itself when its merged sprint PR names it with a closing keyword: such a
closed sprint is treated as one whose PR just merged, so its resolved tickets close and the rest
move to the backlog at once, not at the release; its release issue is left alone, and a sprint
closed by hand, without a merged sprint PR that closes it, closes nothing (#749).

The workflow's PR trigger names the integration branch only as the installer last wrote it, so
every run reads the `branches` filter of `.github/workflows/project-sync.yml` and warns, naming
both values and the file, when it does not name the integration branch; the fix is an update run
from a template checkout. Without that file the run prints nothing (#749); a file that exists
but cannot be read gives a warning, and the run goes on (#754).

A patch sprint is a sprint issue without a `**Sprint branch**:` line: its tickets' PRs go
straight into `dev` (a patch release, the pressing-issue protocol). Its Status follows its
tickets: Integrated when every ticket is Integrated or Done, In progress once any ticket has
started, else Ready (Backlog without tickets). An issue in an open milestone that is neither a
sprint nor a ticket is backlog work: it is Backlog until a PR for it is open (In progress as a
draft, else In review) or a PR closing it has merged (Integrated), and Done when closed. A pushed
branch or a merged `Refs #N` PR alone does not take it off the backlog (template ADR 0017).

A reported issue planned into tickets is named on each ticket's `**Resolves**: #<n>[, #<m>]`
line, and one split across several tickets is named by every one of them (#754). Such an issue
in an open milestone follows the tickets naming it, whatever its own PRs say: Integrated once
every one is Integrated or Done, In progress once one has started, else Backlog. A ticket closed
as not planned (or as a duplicate) neither counts nor blocks; when every ticket naming it was,
the issue is not Integrated, so a release keeps it open, and every run names it. Once
Integrated, the release closes it with its milestone like any Integrated issue. A malformed
line names nothing here (`scripts/sprint_issues.py` and `scripts/sprint_preflight.py` reject
it), and an issue no ticket names keeps the rule above.

A milestone is named `M<nn> — <Description> (vX.Y.Z)`: `nn` numbers milestones in release order,
zero-padded to two digits so titles sort in that order as text (template ADR 0019), an em dash
follows the number, and the parentheses hold the release that closes it. The earlier form
without the dash, `M<nn> <Description> (vX.Y.Z)`, is accepted too (template ADR 0035). The run
names each open milestone named otherwise, with the padded title (keeping its dash) for a
one-digit `M<n>`, and warns when open milestones mix number widths;
warnings change nothing. An unpadded `M<n>` title and the version-first
`vX.Y.Z: <description>` of template 0.13.1 are still read. A published release or a pushed tag
`vX.Y.Z` counts as the release only once its commit is reachable from the repository's default
branch (template ADR 0033): a tag not yet there closes nothing, and the run says so. The release
closes that open milestone, under the same rule as sprints, together with its Integrated
standalone issues, its Integrated patch sprints and their tickets (merged into `dev`, so shipped
in the release), and the Integrated open tickets of its closed sprints (the release issue, linked under its sprint after the sprint
PR merged) whose work is in `dev`: a PR closing the ticket merged into `dev`, or the sprint PR
merged into `dev`, or into `proto/<name>` before that branch merged into `dev`. Each closes
before the milestone; a ticket of a sprint closed without reaching `dev` keeps it open, as does
any other issue still open in it, and the run says which. Once the release counts, its
release issue (the one whose `**Ticket branch**:` line is `chore/release-X.Y.Z`) is Integrated
and closes with it when the merged release PR from the integration branch `dev` into the
default branch names it (`Refs #N` or a closing keyword), with or without a version-bump PR
into `dev`; a PR from any other head, such as a hotfix, completes no issue this way
(template ADR 0033).

A hotfix (template ADR 0043) is released from a milestone `Hotfix vX.Y.Z — <Summary>`, which
takes no `M<nn>`, so a hotfix consumes no planned milestone number (amendment of 2026-11-09,
#613; a milestone named `M<nn> — Hotfix <summary> (vX.Y.Z)` before it is still read), whose
patch sprint holds the hotfix ticket, on a `hotfix/X.Y.Z-<slug>` branch of the milestone's own
version, and the back-merge issue. A version may have a fourth part, `X.Y.Z.N`, in a
calendar-versioned project, in the milestone title, the tag and both branches. The hotfix PR into the default branch is the
patch's release PR, so there is no release issue: the hotfix ticket is Integrated when that PR
merges (GitHub closes it, since the PR's base is the default branch), and the back-merge issue
when its PR into `dev` merges, from the default branch or from `chore/hotfix-X.Y.Z-into-dev`.
The milestone and its patch sprint close once the tag is on the default branch and every
back-merge issue is Integrated; until then a released hotfix stays open and the run warns that
its back-merge has not merged, or that the milestone holds no back-merge issue. A milestone
without such a hotfix ticket keeps the rules above, whatever its title. A catch-up PR from `dev`
into a sprint or prototype branch, which brings a released hotfix into it, is no ticket PR:
it changes no issue's status, even when its body names one. The sync manages no labels, no
views and no field but Status and `Pull request` (below): the maintainer creates the `hotfix`
label, the board's `Class of service` field (`Standard`, `Expedite`) and its "Hotfixes" view,
and the Lead sets `Class of service` to `Expedite` on the hotfix ticket when it plans the
hotfix (#613).

One record per piece of work (#616): the run links first, reports second, and creates an issue
only for an orphan PR, behind a switch (below). A PR resolves to its ticket by a fixed chain,
first match wins: a closing keyword or `Refs #N`; the ticket whose `**Ticket branch**:` line is the PR's head; the ticket of an earlier PR with
the same head SHA, or of the PR its `Replaces #N` line names, whose relation to the ticket
(closing or partial) the PR carries over. A ticket in an open milestone with no parent (an open
issue with a `**Ticket branch**:` line, neither a sprint nor `proposed`) is linked under the
open sprint issue of its milestone that the ticket's branch fits, when exactly one fits however
many others the milestone holds (#1124): a numbered ticket or the sprint changelog of the
sprint with that number, or a `<type>/<slug>` ticket of a patch sprint. A ticket whose branch
names another sprint (returned to the backlog, template ADR 0017) and the release issue (linked
by hand once its sprint is closed) are left alone. When its branch fits two or more open sprint
issues the run names them and links nothing; a ticket that fits none is not named. The link uses the
REST sub-issue API, as `scripts/sprint_issues.py` does; it
is written with `--apply`, else the `gh api` command is printed, and every link is printed. The
rest of the run is planned as it will be once the links are made. Every run also prints a
`Duplicates` section listing open tickets that name the same branch, open PRs from one branch of
one repository (long-lived heads aside; a fork's branch is another head), and open tickets with
equal normalised titles in one milestone; it fixes none of them.

An orphan PR (#619, template ADR 0060) is an open ticket PR with an open milestone that resolves
to no issue by the chain above and whose number no ticket's marker
`<!-- project-sync: adopted-pr <owner/repo>#<n> -->` names. With `project_sync_adopt_orphan_prs`
true in `.agents/config.json` (default false), `--apply` gives it exactly one ticket: the run
reads the milestone's issues again just before writing and creates none when one carries the
marker or the PR's head on its `**Ticket branch**:` line; otherwise it creates the ticket with
the marker, that branch line, the PR's title and milestone, links it under the milestone's
single open sprint issue, and names it in a PR comment. It never closes or relabels anything,
and a run without `--apply` prints what it would create. A PR that continues an earlier one
(`Replaces #N`, or the same head SHA) is never adopted, since that PR's ticket carries over; a
fork's PR, a milestone without exactly one open sprint issue, and every orphan while the switch
is off are named and left alone. The workflow's concurrency group runs one sync at a time.

Each ticket's board item carries its PR in a `Pull request` text field, which
`project_board.py` adds to the board and the "Current sprint" view: the open closing PR, else
the newest merged one, else a `Refs #N` PR, so the card names its PR when GitHub's linked-PR
chip is empty. The field is written where it differs, never cleared, and a board without it is
named once per run. PRs are never added to the board as items of their own.

Only sprints, their tickets, issues in open milestones, and pull requests on the board are
touched; every other item keeps the status set by hand. Open ones missing from the board are
added.

Usage:
  project_sync.py [--apply] [--close-merged] [--project NUMBER] [--owner LOGIN]

Without `--apply` it prints the changes and writes nothing. Only `--apply --close-merged`
closes issues and milestones: the workflow passes both, while a hand-run `--apply` after a
sprint merge prints the `gh issue close` commands instead, so rerun it with `--close-merged`
(or run those commands) to close the sprint. The board is project
`github_project_number` from `.agents/config.json`, owned by `PROJECT_OWNER` or else the
repository owner; `--project` and `--owner` override both. Tokens: `GITHUB_TOKEN` for the
repository and `PROJECT_TOKEN` for the board (in the workflow); locally both come from
`gh auth token`, which needs the `project` scope (`gh auth refresh -s project`).
"""
from __future__ import annotations

import argparse
import http.client
import json
import os
import re
import shlex
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Optional, Union

# The integration branch when `.agents/config.json` names none (`integration_branch`, #551).
INTEGRATION_BRANCH = "dev"
# The installed workflow, whose PR trigger names the integration branch as written (#749).
WORKFLOW_PATH = ".github/workflows/project-sync.yml"
# A configured integration branch: a plain branch name, which the installer also writes into the
# workflow's `branches` filter, so no glob character, quote, space, `..`, or leading `-`.
BRANCH_NAME = re.compile(r"^(?!.*\.\.)(?!.*//)[A-Za-z0-9_][A-Za-z0-9._/-]*(?<![./])$")
PROTOTYPE_BRANCH = re.compile(r"^proto/.+")
SPRINT_LABEL = "sprint"
PROPOSED_LABEL = "proposed"
# A sprint inserted between two others takes a letter: sprint 2b, tickets 2b.1, 2b.2, ...
SPRINT_BRANCH = re.compile(r"^feat/sprint-\d+[a-z]?-")
# A ticket split by the size cap continues its number: ticket 36.1, then 36.1b (#487).
TICKET_BRANCH = re.compile(r"^[a-z]+/ticket-\d+[a-z]?\.\d+[a-z]?-")
# The hotfix lane (template ADR 0043), mirrored here like the patterns above: a version without
# leading zeros, then a slug. `HOTFIX_BRANCH` and `BACK_MERGE_BRANCH` equal the ones in
# `scripts/lib/branches.py`; a test compares them.
_VERSION = r"(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(?:\.(0|[1-9]\d*))?"
HOTFIX_BRANCH = re.compile(rf"^hotfix/{_VERSION}-[a-z0-9]+(?:-[a-z0-9]+)*$")
BACK_MERGE_BRANCH = re.compile(rf"^chore/hotfix-{_VERSION}-into-dev$")
CLOSING_REFERENCE = re.compile(
    r"\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)\s*:?\s+#(\d+)\b", re.IGNORECASE
)
RELATED_REFERENCE = re.compile(r"\b(?:refs?|references|part of)\s*:?\s+#(\d+)\b", re.IGNORECASE)
# A PR that takes over an earlier PR's work names it: `Replaces #N` (#616).
REPLACES_REFERENCE = re.compile(r"\breplaces\s*:?\s+#(\d+)\b", re.IGNORECASE)
# A ticket planned from a reported issue names it on a line of its body: `**Resolves**: #<n>`,
# or `#<n>, #<m>` (#754). `RESOLVES_VALUE` equals the one in `scripts/sprint_issues.py`, which
# rejects a malformed line; a test compares them. A malformed line names nothing here.
RESOLVES_LINE = re.compile(r"^\*\*Resolves\*\*:(.*)$", re.MULTILINE)
RESOLVES_VALUE = re.compile(r"\s*#[1-9]\d*(?:\s*,\s*#[1-9]\d*)*\s*")
# A code fence is read as in `scripts/lib/fences.py`, the template's one fence reader (#1505):
# a `**Resolves**:` line inside a fence the reader is sure of names nothing (#794, #804). The
# component ships alone, so it keeps this copy; a test compares the two.
LINE_END = re.compile(r"\r\n|\r|\n")
FENCE = re.compile(r"^( {0,3})(`{3,}|~{3,})(.*)$")
FENCE_CONTAINER = re.compile(
    r"^(?:[ \t]*(?:>|[-+*](?=[ \t]|$)|\d{1,9}[.)](?=[ \t]|$)))*[ \t]*")
HTML_RAW = tuple(
    (re.compile(start, re.IGNORECASE), re.compile(end, re.IGNORECASE)) for start, end in (
        (r"<(?:pre|script|style|textarea)(?:[\s>]|$)", r"</(?:pre|script|style|textarea)>"),
        (r"<!--", r"-->"), (r"<\?", r"\?>"), (r"<!\[CDATA\[", r"\]\]>"), (r"<![A-Za-z]", r">")))
# How a closed ticket that did not land was closed: it neither counts nor blocks (#754).
NOT_PLANNED = frozenset({"NOT_PLANNED", "DUPLICATE"})
# The sprint a ticket's branch names: `<type>/ticket-<N>.<M>-<slug>`, or the sprint changelog
# `docs/sprint-<N>-changelog`; a sprint issue's number is on its `feat/sprint-<N>-` line.
TICKET_SPRINT = re.compile(
    r"^[a-z]+/ticket-(\d+[a-z]?)\.\d+[a-z]?-|^docs/sprint-(\d+[a-z]?)-changelog$")
SPRINT_NUMBER = re.compile(r"^feat/sprint-(\d+[a-z]?)-")
# The release issue's branch: it is linked under its sprint by hand once the sprint is closed.
RELEASE_ISSUE_BRANCH = re.compile(r"^chore/release-v?\d+\.\d+\.\d+$")
CONVENTIONAL_PREFIX = re.compile(r"^[a-z]+(?:\([^)]*\))?!?:\s*", re.IGNORECASE)
SPRINT_MARKER = "**Sprint branch**:"
TICKET_MARKER = "**Ticket branch**:"
BRANCH_LINE = re.compile(r"\*\*(?:Sprint|Ticket) branch\*\*:\s*`([^`]+)`")
# A release version: three parts, or four in a calendar-versioned project (`v0.26.45.1`, #613).
_RELEASE = r"v\d+\.\d+\.\d+(?:\.\d+)?"
# A milestone's release: `M<nn> <Description> (vX.Y.Z)`, `Hotfix vX.Y.Z — <Summary>` (#613), or
# `vX.Y.Z: <description>` (template 0.13.1).
MILESTONE_VERSION = re.compile(
    rf"^({_RELEASE})\b(?!\.)|^Hotfix ({_RELEASE}) — |\(({_RELEASE})\)\s*$")
# A milestone's name: `M<nn> — <Description> (vX.Y.Z)`, or the earlier form without the em
# dash, which stays accepted while projects rename at their own pace (template ADR 0035); or a
# hotfix's, `Hotfix vX.Y.Z — <Summary>`, which takes no `M<nn>` so the plan's numbering skips
# it, and names its version once (template ADRs 0019 and 0043, amendments of 2026-11-09, #613).
MILESTONE_NAME = re.compile(rf"^(?:M\d{{2,}} (?:— )?(?!—)\S(?:.*\S)? \({_RELEASE}\)"
                            rf"|Hotfix {_RELEASE} — (?!.*\(v\d)\S(?:.*\S)?)$")
MILESTONE_FORM = ("`M<nn> — <Description> (vX.Y.Z)` (or the earlier "
                  "`M<nn> <Description> (vX.Y.Z)`), or for a hotfix `Hotfix vX.Y.Z — <Summary>`")
MILESTONE_NUMBER = re.compile(r"^M(\d+) ")
RELEASE_TAG = re.compile(rf"^{_RELEASE}$")
STATUSES = ("Backlog", "Ready", "In progress", "In review", "Integrated", "Done")
CARDINALITY_THRESHOLD = 200  # Recommended active board cardinality (N < 200)


class _Transport(Exception):
    """A failed attempt: the raw error (to judge it) and the SyncError to raise."""

    def __init__(self, error: Exception, final: "SyncError"):
        super().__init__(str(final))
        self.error = error
        self.final = final


class SyncError(Exception):
    """The board could not be brought in step with the repository."""


# ─── Repository state ─────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Issue:
    number: int
    state: str  # OPEN or CLOSED
    labels: frozenset = frozenset()
    body: str = ""
    sub_issues: tuple = ()
    node_id: str = ""
    title: str = ""
    parent: str = ""  # `<owner>/<repo>#<n>` of its parent issue; empty: it has none
    database_id: int = 0  # the REST id the sub-issue API takes
    state_reason: str = ""  # GitHub's `stateReason`: COMPLETED, NOT_PLANNED, ...; empty: none

    @property
    def open(self) -> bool:
        return self.state == "OPEN"

    @property
    def not_planned(self) -> bool:
        """Closed as not planned (or as a duplicate): its work did not land (#754)."""
        return not self.open and self.state_reason in NOT_PLANNED

    @property
    def branch(self) -> Optional[str]:
        return branch_line(self.body)


@dataclass(frozen=True)
class PullRequest:
    number: int
    state: str  # OPEN, MERGED, or CLOSED
    base: str
    head: str
    body: str = ""
    draft: bool = False
    merged_at: Optional[str] = None  # ISO 8601, from GitHub's `mergedAt`
    head_sha: str = ""
    title: str = ""
    milestone: Optional[int] = None  # its milestone's number; None: it has none
    head_repo: str = ""  # `<owner>/<repo>` of its head branch; empty: unknown (a deleted fork)


@dataclass
class Snapshot:
    """Everything the plan reads: sprints and their tickets, PRs, branches, milestones."""
    sprints: list
    tickets: dict  # number -> Issue
    prs: list
    branches: frozenset = frozenset()
    # [{"number": .., "title": .., "issues": [numbers]}]
    open_milestones: list = field(default_factory=list)
    # published release tags and `vX.Y.Z` tags whose commit is on the default branch
    releases: frozenset = frozenset()
    milestone_issues: dict = field(default_factory=dict)  # number -> Issue, open milestones
    default_branch: str = ""  # read only when an open milestone's release was tagged
    unreachable: frozenset = frozenset()  # open milestones' tags not on the default branch
    # The branch sprint PRs merge into: `integration_branch` from `.agents/config.json`, or `dev`, or
    # the default branch when the key is absent and the repository has no `dev` (#551).
    integration_branch: str = INTEGRATION_BRANCH
    repo: str = ""  # `<owner>/<repo>`, which the adoption marker names (#619)


@dataclass(frozen=True)
class BoardItem:
    item_id: str
    status: Optional[str]
    pull_request: Optional[str] = None  # its `Pull request` text field (#619)


# ─── Actions ──────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class SetStatus:
    number: int
    status: str
    before: Optional[str]
    item_id: Optional[str]  # None: add the issue to the board first
    node_id: str = ""


@dataclass(frozen=True)
class CloseSprint:
    sprint: int
    pr_number: int  # the sprint PR into `dev`, or the prototype PR that took it there
    tickets: tuple  # open tickets, closed before the sprint
    prototype: str = ""  # the `proto/<name>` branch the sprint merged into, if any
    branch: str = INTEGRATION_BRANCH  # the integration branch it reached
    # GitHub closed the sprint on the merge (the integration branch is the default branch,
    # #749): only its tickets are closed.
    sprint_closed: bool = False


@dataclass(frozen=True)
class SprintMergedElsewhere:
    """A sprint PR merged into a branch that is neither the integration branch nor a prototype
    branch: the sprint is not closed and keeps its status, and the run says why (#551)."""
    sprint: int
    pr_number: int
    base: str
    branch: str  # the integration branch


@dataclass(frozen=True)
class CloseMilestone:
    number: int
    title: str
    issues: tuple = ()  # its Integrated issues, closed before the milestone
    release: str = ""  # the release tag that shipped it


@dataclass(frozen=True)
class KeepMilestoneOpen:
    number: int
    title: str
    reason: str  # the issues still open in a released milestone


@dataclass(frozen=True)
class ReleaseNotOnDefaultBranch:
    """A milestone's release tag whose commit the default branch does not contain yet."""
    number: int
    title: str
    release: str
    branch: str


@dataclass(frozen=True)
class BackMergePending:
    """A released hotfix whose back-merge into `dev` has not merged (a warning)."""
    number: int
    title: str
    release: str
    issues: str  # the back-merge issues not yet Integrated; empty: the milestone holds none
    branch: str = INTEGRATION_BRANCH  # the integration branch the back-merge goes into


@dataclass(frozen=True)
class MoveToBacklog:
    """An open ticket no merged PR resolved, leaving its closing sprint for the backlog."""
    number: int
    sprint: int
    reason: str
    node_id: str = ""
    sprint_node_id: str = ""
    item_id: Optional[str] = None  # its board item; None: add it to the board first
    before: Optional[str] = None  # its board status
    board: bool = False  # whether the board was read: without it no status is set


@dataclass(frozen=True)
class LinkTicket:
    """A ticket with no parent, linked under the one open sprint issue of its milestone that its
    branch fits (#616, #1124)."""
    number: int
    sprint: int
    milestone: str  # the title of the milestone both are in
    database_id: int  # the ticket's REST id, which the sub-issue API takes


@dataclass(frozen=True)
class ParentUnclear:
    """A ticket with no parent whose branch fits several open sprint issues of its milestone:
    none is linked."""
    number: int
    milestone: str
    candidates: tuple  # the open sprint issues of its milestone that its branch fits


@dataclass(frozen=True)
class KeepSprintOpen:
    sprint: int
    reason: str  # why a sprint that may have reached `dev` is not closed
    branch: str = INTEGRATION_BRANCH  # the integration branch


@dataclass(frozen=True)
class AdoptPullRequest:
    """An orphan PR that gets one ticket under its milestone's single open sprint (#619)."""
    number: int
    title: str
    head: str
    milestone: int  # the milestone's number, which the new ticket takes
    milestone_title: str
    sprint: int
    repo: str  # `<owner>/<repo>`, which the marker names


@dataclass(frozen=True)
class OrphanPullRequest:
    """An orphan PR the run reports and does not adopt, with the reason (#619)."""
    number: int
    milestone: str  # the milestone's title
    reason: str


@dataclass(frozen=True)
class SetPullRequest:
    """The `Pull request` text field of a ticket's board item, so its card names its PR."""
    number: int
    item_id: str
    value: str
    before: Optional[str]


@dataclass(frozen=True)
class ResolversNotPlanned:
    """A reported issue every ticket naming it on a `**Resolves**:` line was closed as not
    planned: it stays open, and the run names it (#754)."""
    number: int
    tickets: tuple


Action = Union[SetStatus, CloseSprint, CloseMilestone, KeepSprintOpen, KeepMilestoneOpen,
               MoveToBacklog, ReleaseNotOnDefaultBranch, BackMergePending, LinkTicket,
               ParentUnclear, SprintMergedElsewhere, AdoptPullRequest, OrphanPullRequest,
               SetPullRequest, ResolversNotPlanned]


# ─── Pure rules ───────────────────────────────────────────────────────────────

def branch_line(body: Optional[str]) -> Optional[str]:
    """The branch named on a `**Sprint branch**:` or `**Ticket branch**:` line."""
    found = BRANCH_LINE.search(body or "")
    return found.group(1) if found else None


def closing_references(body: Optional[str]) -> list:
    """Issue numbers named by closing keywords, sorted and without duplicates."""
    return sorted({int(n) for n in CLOSING_REFERENCE.findall(body or "")})


def related_references(body: Optional[str]) -> list:
    """Issue numbers named by `Refs #N` (a PR that is part of the issue's work)."""
    return sorted({int(n) for n in RELATED_REFERENCE.findall(body or "")})


def replaces_references(body: Optional[str]) -> list:
    """PR numbers named by `Replaces #N` (a PR that takes over an earlier PR's work)."""
    return sorted({int(n) for n in REPLACES_REFERENCE.findall(body or "")})


def _fence_closer(lines: list, start: int, fence: str) -> Optional[int]:
    """The index of the line that closes `fence`, opened on line `start`, or None."""
    closer = re.compile(rf" {{0,3}}{re.escape(fence[0])}{{{len(fence)},}}[ \t]*")
    return next((at for at in range(start + 1, len(lines)) if closer.fullmatch(lines[at])), None)


def unfenced_lines(body: Optional[str]) -> list:
    """The lines of `body` without the fenced code the reader is sure of, as
    `scripts/lib/fences.py` reads them (#794, #804, #1505).

    A line ends only at LF, CR or CRLF. A fence is skipped only when its opener sits at most one
    space in from the margin and a matching fence closes it; a backtick fence with a backtick in
    its info string is no fence; from a fence indented two or three spaces, or a line that may
    start an HTML block, on, no fence is skipped. Anything else is read, never less than GitHub
    shows as text.
    """
    lines, out = LINE_END.split(body or ""), []
    fences, raw_end, at = True, None, 0
    while at < len(lines):
        line = lines[at]
        opener = FENCE.match(line) if raw_end is None else None
        if opener and opener.group(2)[0] == "`" and "`" in opener.group(3):
            opener = None
        if opener and fences and len(opener.group(1)) < 2:
            end = _fence_closer(lines, at, opener.group(2))
            if end is not None:
                at = end + 1
                continue
        elif opener:
            fences = False
        content = line[FENCE_CONTAINER.match(line).end():]
        if raw_end is None and content.startswith("<"):
            fences = False
            raw_end = next((end for start, end in HTML_RAW if start.match(content)
                            and not end.search(content, 1)), None)
        elif raw_end is not None and raw_end.search(line):
            raw_end = None
        out.append(line)
        at += 1
    return out


def resolved_issues(body: Optional[str]) -> list:
    """Reported issue numbers a ticket's well-formed `**Resolves**:` lines outside a code fence
    name, sorted and without duplicates (#754, #804)."""
    return sorted({int(n) for line in unfenced_lines(body)
                   for found in [RESOLVES_LINE.match(line)]
                   if found and RESOLVES_VALUE.fullmatch(found.group(1))
                   for n in re.findall(r"#(\d+)", found.group(1))})


def milestone_version(title: str) -> Optional[str]:
    """The release `vX.Y.Z` (or `vX.Y.Z.N`) a milestone title names first, after `Hotfix `, or
    last, else None."""
    found = MILESTONE_VERSION.search(title or "")
    return next(version for version in found.groups() if version) if found else None


def milestone_name_warnings(snapshot: Snapshot) -> list:
    """A line for each open milestone not named `M<nn> — <Description> (vX.Y.Z)`, the earlier
    `M<nn> <Description> (vX.Y.Z)`, or `Hotfix vX.Y.Z — <Summary>`, with the padded title, dash
    kept, when only a one-digit number is wrong (template ADRs 0019, 0035, #613)."""
    warnings = []
    for milestone in snapshot.open_milestones:
        title = milestone["title"] or ""
        if MILESTONE_NAME.match(title):
            continue
        line = f"Milestone {title!r} is not named {MILESTONE_FORM}"
        padded = MILESTONE_NUMBER.sub(lambda found: f"M{int(found.group(1)):02d} ", title, 1)
        if padded != title and MILESTONE_NAME.match(padded):
            line += f"; rename it to {padded!r}"
        warnings.append(line + ".")
    return warnings


def milestone_width_warnings(snapshot: Snapshot) -> list:
    """A line when open `M<n>` milestones mix number widths (`M7` and `M10`), which breaks
    their order as text (template ADR 0019)."""
    numbered = [(len(found.group(1)), milestone["title"])
                for milestone in snapshot.open_milestones
                if (found := MILESTONE_NUMBER.match(milestone["title"] or ""))]
    if len({width for width, _ in numbered}) < 2:
        return []
    titles = ", ".join(repr(title) for _, title in numbered)
    return [f"Open milestones mix number widths ({titles}), so their titles do not sort in "
            "release order; pad every number to the same width."]


def catch_up_pr(pr: PullRequest, integration: str = INTEGRATION_BRANCH) -> bool:
    """Whether the PR brings the integration branch (`dev`) into a sprint or prototype branch,
    such as a released hotfix after its back-merge (template ADR 0043)."""
    return pr.head == integration and bool(
        SPRINT_BRANCH.match(pr.base) or PROTOTYPE_BRANCH.match(pr.base))


def ticket_pr(pr: PullRequest, integration: str = INTEGRATION_BRANCH) -> bool:
    """Whether the PR can be a ticket's PR. Sprint and prototype PRs list tickets with closing
    keywords, and a catch-up PR from the integration branch carries other work: neither is a
    ticket PR."""
    return not (SPRINT_BRANCH.match(pr.head) or PROTOTYPE_BRANCH.match(pr.head)
                or catch_up_pr(pr, integration))


def pr_relation(pr: PullRequest, ticket: Issue) -> Optional[str]:
    """"closing" for a PR that completes the ticket (a closing keyword, or its ticket branch
    without `Refs #N`), "partial" for a `Refs #N` PR, else None."""
    # `Refs #N` marks a partial PR, even from the ticket's own branch.
    partial = ticket.number in related_references(pr.body)
    if (ticket.number in closing_references(pr.body)
            or (ticket.branch and pr.head == ticket.branch and not partial)):
        return "closing"
    return "partial" if partial else None


def work_issues(snapshot: Snapshot) -> dict:
    """Every ticket and milestone issue the snapshot holds, sprints left out: number -> Issue."""
    found = {**snapshot.milestone_issues, **snapshot.tickets}
    return {number: issue for number, issue in sorted(found.items())
            if SPRINT_LABEL not in issue.labels}


def _named_ticket(pr: PullRequest, issues: dict) -> Optional[int]:
    """The first two links of the resolve chain: the issue a closing keyword names, else one
    `Refs #N` names, else the ticket whose `**Ticket branch**:` line is the PR's head."""
    named = closing_references(pr.body) or related_references(pr.body)
    if named:
        return named[0]
    on_branch = [issue for issue in issues.values()
                 if TICKET_MARKER in issue.body and issue.branch == pr.head]
    on_branch.sort(key=lambda issue: (not issue.open, issue.number))
    return on_branch[0].number if on_branch else None


def _predecessors(pr: PullRequest, snapshot: Snapshot) -> list:
    """The earlier PRs this one continues: those with its head SHA, then those it replaces."""
    same_head = sorted((other for other in snapshot.prs if pr.head_sha
                        and other.head_sha == pr.head_sha and other.number < pr.number),
                       key=lambda other: other.number)
    by_number = {other.number: other for other in snapshot.prs}
    return same_head + [by_number[n] for n in replaces_references(pr.body) if n in by_number]


def _resolve(pr: PullRequest, snapshot: Snapshot, issues: dict, seen: frozenset):
    """(ticket, the PR that names it) by the resolve chain, or None."""
    found = _named_ticket(pr, issues)
    if found is not None:
        return found, pr
    seen = seen | {pr.number}
    for earlier in _predecessors(pr, snapshot):
        if earlier.number in seen or not ticket_pr(earlier, snapshot.integration_branch):
            continue
        result = _resolve(earlier, snapshot, issues, seen)
        if result is not None:
            return result
    return None


def resolve_pr(pr: PullRequest, snapshot: Snapshot) -> Optional[int]:
    """The ticket a PR belongs to, by a fixed chain where the first match wins (#616): a closing
    keyword or `Refs #N`; the ticket whose `**Ticket branch**:` line is the PR's head; the ticket
    of an earlier PR with the same head SHA, or of a PR it names with `Replaces #N`. None when
    nothing matches. A match creates nothing."""
    result = _resolve(pr, snapshot, work_issues(snapshot), frozenset())
    return result[0] if result else None


def ticket_status(ticket: Issue, snapshot: Snapshot) -> str:
    if not ticket.open:
        return "Done"
    if PROPOSED_LABEL in ticket.labels:
        return "Backlog"
    branch = ticket.branch
    closing, related = [], []
    first_with_head: dict = {}
    for pr in snapshot.prs:
        if pr.head_sha:
            first_with_head[pr.head_sha] = min(pr.number,
                                               first_with_head.get(pr.head_sha, pr.number))
    issues = None
    for pr in snapshot.prs:
        if pr.state == "CLOSED" or not ticket_pr(pr, snapshot.integration_branch):
            continue
        relation = pr_relation(pr, ticket)
        # A PR that names no ticket continues the one of the PR it replaces (#616), with that
        # PR's relation to it.
        if relation is None and (replaces_references(pr.body) or (
                pr.head_sha and first_with_head[pr.head_sha] < pr.number)):
            issues = work_issues(snapshot) if issues is None else issues
            if _named_ticket(pr, issues) is None:
                result = _resolve(pr, snapshot, issues, frozenset())
                if result is not None and result[0] == ticket.number:
                    relation = pr_relation(result[1], ticket)
        if relation == "closing":
            closing.append(pr)
        elif relation == "partial":
            related.append(pr)
    prs = closing + related
    # An open closing PR reopens the work; an open `Refs #N` PR (a changelog or docs PR) only
    # refers to it, so it does not take an Integrated ticket back to In review (#263).
    if any(pr.state == "OPEN" and not pr.draft for pr in closing):
        return "In review"
    if any(pr.state == "MERGED" for pr in closing):
        return "Integrated"
    if any(pr.state == "OPEN" and not pr.draft for pr in related):
        return "In review"
    if (any(pr.state == "OPEN" for pr in prs) or any(pr.state == "MERGED" for pr in related)
            or (branch and branch in snapshot.branches)):
        return "In progress"
    return "Ready"


def backlog_status(issue: Issue, snapshot: Snapshot) -> str:
    """An issue outside any sprint: Backlog until a PR for it is open or a PR closing it has
    merged; a pushed branch or a merged `Refs #N` PR alone leaves it there (template ADR 0017)."""
    status = ticket_status(issue, snapshot)
    if status == "Ready":
        return "Backlog"
    if status == "In progress" and not any(
            pr.state == "OPEN" and (closes_ticket(pr, issue)
                                    or issue.number in related_references(pr.body))
            for pr in snapshot.prs):
        return "Backlog"
    return status


def resolvers(issue: Issue, snapshot: Snapshot) -> list:
    """The tickets whose `**Resolves**:` line names the issue, by number (#754)."""
    return [ticket for number, ticket in work_issues(snapshot).items()
            if number != issue.number and issue.number in resolved_issues(ticket.body)]


def reported_status(issue: Issue, snapshot: Snapshot) -> tuple:
    """(status, the tickets naming it) of an issue outside any sprint. Without a ticket that
    names it on a `**Resolves**:` line, it is `backlog_status` (template ADR 0017). Otherwise it
    follows those tickets, however its own PRs read (a part's PR may say `Closes #<issue>`):
    Integrated once each is Integrated or Done, In progress once one has started, else Backlog.
    A ticket closed as not planned neither counts nor blocks; when every one was, the issue
    is not Integrated, so it stays open (#754)."""
    naming = resolvers(issue, snapshot)
    if not issue.open or not naming:
        return backlog_status(issue, snapshot), naming
    counted = [ticket_status(ticket, snapshot) for ticket in naming if not ticket.not_planned]
    if not counted:
        status = backlog_status(issue, snapshot)
        return ("Backlog" if status == "Integrated" else status), naming
    if all(status in ("Integrated", "Done") for status in counted):
        return "Integrated", naming
    if any(status not in ("Backlog", "Ready") for status in counted):
        return "In progress", naming
    return "Backlog", naming


def sprint_pr(sprint: Issue, snapshot: Snapshot) -> Optional[PullRequest]:
    """The sprint's PR into the integration branch (`dev`) or `proto/<name>`: merged into the
    integration branch first, then merged into a prototype branch, else an open one."""
    branch, integration = sprint.branch, snapshot.integration_branch
    if not branch:
        return None
    candidates = [pr for pr in snapshot.prs
                  if pr.head == branch and pr.state != "CLOSED"
                  and (pr.base == integration or PROTOTYPE_BRANCH.match(pr.base))]
    candidates.sort(key=lambda pr: (pr.state != "MERGED", pr.base != integration))
    return candidates[0] if candidates else None


def merged_elsewhere(sprint: Issue, snapshot: Snapshot) -> Optional[PullRequest]:
    """A merged PR from the sprint branch into another branch than the integration branch or a
    prototype branch, such as `main` where the integration branch is `dev` (#551): the sync
    does not act on it, and reports it."""
    if not sprint.branch:
        return None
    merged = [pr for pr in snapshot.prs if pr.head == sprint.branch and pr.state == "MERGED"
              and pr.base != snapshot.integration_branch and not PROTOTYPE_BRANCH.match(pr.base)]
    return min(merged, key=lambda pr: pr.number) if merged else None


def merge_time(pr: PullRequest) -> Optional[datetime]:
    """When the PR merged, or None when GitHub gave no readable time."""
    try:
        merged = datetime.fromisoformat((pr.merged_at or "").replace("Z", "+00:00"))
    except ValueError:
        return None
    return merged if merged.tzinfo is not None else None  # GitHub's times carry a zone


def prototype_pr(sprint: PullRequest, snapshot: Snapshot) -> tuple:
    """The PR that took a sprint into `dev` with its prototype branch: the earliest
    `proto/<name>` -> `dev` merge at or after the sprint PR's merge into `proto/<name>`.

    Returns (PullRequest or None, reason). The reason is set when a merge time needed to decide
    is unknown: the sprint then stays open rather than being closed on a guess.
    """
    merged = [pr for pr in snapshot.prs if pr.head == sprint.base
              and pr.base == snapshot.integration_branch and pr.state == "MERGED"]
    if not merged:
        return None, ""
    since = merge_time(sprint)
    if since is None:
        return None, f"the merge time of sprint PR #{sprint.number} is unknown"
    times = {pr.number: merge_time(pr) for pr in merged}
    later = [pr for pr in merged if times[pr.number] is not None and times[pr.number] >= since]
    if later:
        return min(later, key=lambda pr: (times[pr.number], pr.number)), ""
    unknown = [f"#{pr.number}" for pr in merged if times[pr.number] is None]
    if unknown:
        return None, f"the merge time of prototype PR {', '.join(unknown)} is unknown"
    return None, ""  # merged into `proto/<name>` after its last merge into `dev`


def dev_arrival(sprint: Issue, snapshot: Snapshot) -> tuple:
    """The PR that took the sprint's work into `dev`: its sprint PR merged into `dev`, or the
    `proto/<name>` -> `dev` PR after the sprint PR merged into the prototype branch.

    Returns (PullRequest or None, reason); the reason is set when an unknown merge time keeps
    the answer open.
    """
    pr = sprint_pr(sprint, snapshot)
    if pr is None or pr.state != "MERGED":
        return None, ""
    if pr.base == snapshot.integration_branch:
        return pr, ""
    return prototype_pr(pr, snapshot)


def sprint_in_dev(sprint: Issue, snapshot: Snapshot) -> bool:
    """Whether the sprint's work reached `dev`: its sprint PR merged into `dev`, or into
    `proto/<name>` before that prototype branch merged into `dev`."""
    return dev_arrival(sprint, snapshot)[0] is not None


def closing_sprint_pr(sprint: Issue, snapshot: Snapshot) -> Optional[PullRequest]:
    """The merged sprint PR into the integration branch that names its closed sprint with a
    closing keyword: where the integration branch is the default branch, GitHub closed the
    sprint on that merge (#749). None for an open sprint, or one closed without such a PR."""
    if sprint.open:
        return None
    pr = sprint_pr(sprint, snapshot)
    if (pr is None or pr.state != "MERGED" or pr.base != snapshot.integration_branch
            or sprint.number not in closing_references(pr.body)):
        return None
    return pr


def left_open(sprint: Issue, snapshot: Snapshot) -> list:
    """A closed sprint's open tickets, without its release issue, which is linked under it by
    hand once it closed and ships with the release (template ADR 0033)."""
    return [n for n in sprint.sub_issues if n in snapshot.tickets and snapshot.tickets[n].open
            and not RELEASE_ISSUE_BRANCH.match(snapshot.tickets[n].branch or "")]


def closed_by_merge(sprint: Issue, snapshot: Snapshot) -> Optional[PullRequest]:
    """The sprint PR that closed a sprint whose tickets are still open, where the integration
    branch is the default branch: the run closes them as for an open sprint whose PR merged
    (#749). With `dev`, GitHub ignores the keyword and the sync closes the sprint itself."""
    if snapshot.integration_branch != snapshot.default_branch or not left_open(sprint, snapshot):
        return None
    return closing_sprint_pr(sprint, snapshot)


def closes_ticket(pr: PullRequest, ticket: Issue) -> bool:
    """Whether the PR closes the ticket, by a closing keyword or by its ticket branch."""
    return ticket.number in closing_references(pr.body) or bool(
        ticket.branch and pr.head == ticket.branch
        and ticket.number not in related_references(pr.body))


def ticket_in_dev(ticket: Issue, sprint: Issue, snapshot: Snapshot) -> tuple:
    """Whether a closed sprint's ticket reached `dev`: a PR closing it merged into `dev`, or its
    sprint reached `dev` no earlier than the ticket's own PRs merged into the sprint branch.

    Returns (bool, reason). The reason is set when an unknown merge time keeps the ticket out
    of `dev` rather than guessing.
    """
    if merged_into_dev(ticket, snapshot):
        return True, ""
    arrival, reason = dev_arrival(sprint, snapshot)
    if arrival is None:
        return False, reason
    own = [pr for pr in snapshot.prs if pr.state == "MERGED" and pr.base == sprint.branch
           and ticket_pr(pr, snapshot.integration_branch) and closes_ticket(pr, ticket)]
    if not own:
        return True, ""
    integration = snapshot.integration_branch
    landed = merge_time(arrival)
    if landed is None:
        return False, f"the merge time of PR #{arrival.number} into `{integration}` is unknown"
    for pr in own:
        merged = merge_time(pr)
        if merged is None:
            return False, f"the merge time of PR #{pr.number} is unknown"
        if merged > landed:
            return False, (f"PR #{pr.number} merged into `{sprint.branch}` after PR "
                           f"#{arrival.number} reached `{integration}`")
    return True, ""


def resolved_by_merge(ticket: Issue, sprint: Issue, snapshot: Snapshot) -> bool:
    """Whether a merged ticket PR into the sprint branch or the integration branch closes the
    ticket. A sprint or prototype PR naming the ticket does not: it lists tickets, it does not
    resolve them."""
    return merged_into_dev(ticket, snapshot) or any(
        pr.state == "MERGED" and pr.base == sprint.branch
        and ticket_pr(pr, snapshot.integration_branch)
        and closes_ticket(pr, ticket) for pr in snapshot.prs)


def merged_into_dev(ticket: Issue, snapshot: Snapshot) -> bool:
    """Whether a PR that closes the ticket merged straight into the integration branch (`dev`),
    such as a release bump PR."""
    integration = snapshot.integration_branch
    for pr in snapshot.prs:
        if pr.state != "MERGED" or pr.base != integration or not ticket_pr(pr, integration):
            continue
        if closes_ticket(pr, ticket):
            return True
    return False


def is_release_issue(issue: Optional[Issue], version: str) -> bool:
    """Whether the issue is the release issue of `version` (`vX.Y.Z`): its `**Ticket branch**:`
    line names `chore/release-X.Y.Z` (a `v` before the version is accepted)."""
    branch = issue.branch if issue is not None else None
    names = (f"chore/release-{version[1:]}", f"chore/release-{version}")
    return bool(branch) and branch in names


def back_merge_issues(milestone: dict, version: str, snapshot: Snapshot) -> Optional[list]:
    """The back-merge issues of a hotfix milestone, or None when it is no hotfix milestone.

    A hotfix milestone holds, itself or through its patch sprint, a ticket on the hotfix branch
    `hotfix/X.Y.Z-<slug>` of its own version `vX.Y.Z` (template ADR 0043); its title alone does
    not make it one. A back-merge issue is one whose branch line names `chore/hotfix-X.Y.Z-into-dev`
    of that version, the name reserved for it whether its PR comes from that branch or from
    `main`. Any other issue there is no back-merge issue and is left out: while it is open, it
    keeps the milestone open and the unfinished list names it.
    """
    sprints = {sprint.number: sprint for sprint in snapshot.sprints}
    numbers = list(milestone.get("issues", ()))
    numbers += [n for number in numbers if number in sprints for n in sprints[number].sub_issues]
    issues = {n: snapshot.milestone_issues.get(n) or snapshot.tickets.get(n)
              for n in dict.fromkeys(numbers)}

    def on(pattern: re.Pattern, issue: Issue) -> bool:
        found = pattern.match(issue.branch or "")
        return bool(found) and "v" + ".".join(p for p in found.groups() if p) == version

    def hotfix(issue: Issue) -> bool:
        return on(HOTFIX_BRANCH, issue)

    issues = {n: issue for n, issue in issues.items() if issue is not None}
    if not any(hotfix(issue) for issue in issues.values()):
        return None
    return [n for n, issue in issues.items() if on(BACK_MERGE_BRANCH, issue)]


def shipped_by_release(snapshot: Snapshot) -> set:
    """The release issue of each milestone whose release counts, once the merged release PR from
    the integration branch into the default branch names it (`Refs #N` or a closing keyword):
    it is complete even without a version-bump PR into `dev` (template ADR 0033). A PR from
    any other head, such as a hotfix, completes nothing, and neither does the release PR for
    an issue that is not the release issue: `Refs #N` there may be partial work.

    Where the integration branch is the default branch (a repository without `dev`, #551),
    there is no such PR: a merged sprint PR into the default branch is the release PR."""
    branch = snapshot.default_branch
    if not branch:
        return set()
    one_branch = snapshot.integration_branch == branch

    def release_pr(pr: PullRequest) -> bool:
        if one_branch:
            return bool(SPRINT_BRANCH.match(pr.head))
        return pr.head == snapshot.integration_branch

    named = {number for pr in snapshot.prs
             if pr.state == "MERGED" and pr.base == branch and release_pr(pr)
             for number in closing_references(pr.body) + related_references(pr.body)}
    shipped = set()
    for milestone in snapshot.open_milestones:
        version = milestone_version(milestone["title"])
        if version not in snapshot.releases:
            continue
        for number in milestone.get("issues", ()):
            issue = snapshot.milestone_issues.get(number) or snapshot.tickets.get(number)
            if number in named and is_release_issue(issue, version):
                shipped.add(number)
    return shipped


def sprint_status(sprint: Issue, snapshot: Snapshot) -> str:
    if not sprint.open:
        return "Done"
    if PROPOSED_LABEL in sprint.labels:
        return "Backlog"
    if not sprint.branch:
        return patch_sprint_status(sprint, snapshot)
    pr = sprint_pr(sprint, snapshot)
    if pr is not None and pr.state == "OPEN":
        return "In progress" if pr.draft else "In review"
    if pr is not None and pr.state == "MERGED":
        return "Integrated"  # into `proto/<name>`; a merge into `dev` closes the sprint
    if sprint.branch and sprint.branch in snapshot.branches:
        return "In progress"
    return "Ready" if sprint.sub_issues else "Backlog"


def patch_sprint_status(sprint: Issue, snapshot: Snapshot) -> str:
    """A sprint without a sprint branch: its tickets' PRs go into `dev`, so it follows them."""
    statuses = [ticket_status(snapshot.tickets[n], snapshot)
                for n in sprint.sub_issues if n in snapshot.tickets]
    if not statuses:
        return "Backlog"
    if all(status in ("Integrated", "Done") for status in statuses):
        return "Integrated"
    if any(status not in ("Backlog", "Ready") for status in statuses):
        return "In progress"
    return "Ready"


def pull_request_status(pr: PullRequest) -> str:
    if pr.state == "OPEN":
        return "In progress" if pr.draft else "In review"
    return "Done"


def _belongs_to(branch: str, sprint: Issue) -> bool:
    """Whether a ticket on `branch` can be a ticket of `sprint`: a numbered ticket (or the sprint
    changelog) of the sprint with that number, or a `<type>/<slug>` ticket of a patch sprint."""
    numbered = TICKET_SPRINT.match(branch)
    if sprint.branch is None:
        return numbered is None
    sprint_number = SPRINT_NUMBER.match(sprint.branch)
    return bool(numbered and sprint_number
                and (numbered.group(1) or numbered.group(2)) == sprint_number.group(1))


def auto_parent(snapshot: Snapshot) -> list:
    """Links each ticket in an open milestone that has no parent under the one open sprint issue
    of its milestone that its branch fits, as `scripts/sprint_issues.py` does (#616), however
    many other open sprints the milestone holds (#1124); when its branch fits two or more it
    names them and links nothing.

    A ticket is an open issue with a `**Ticket branch**:` line, neither a sprint nor labelled
    `proposed`. It is linked only under a sprint of its own milestone, and only when its branch
    fits that sprint: a ticket whose branch names another sprint's number was returned to the
    backlog when that sprint closed (template ADR 0017), and the release issue is linked by hand
    once its sprint is closed; both are left alone.
    """
    actions: list = []
    sprints = {sprint.number: sprint for sprint in snapshot.sprints}
    for milestone in snapshot.open_milestones:
        numbers = list(milestone.get("issues", ()))
        candidates = tuple(n for n in numbers if n in sprints and sprints[n].open)
        if not candidates:
            continue
        for number in numbers:
            issue = snapshot.milestone_issues.get(number)
            if (issue is None or not issue.open or issue.parent or number in snapshot.tickets
                    or SPRINT_LABEL in issue.labels or PROPOSED_LABEL in issue.labels
                    or TICKET_MARKER not in issue.body or not issue.branch
                    or RELEASE_ISSUE_BRANCH.match(issue.branch)):
                continue
            # Only the sprints its branch fits are named: a ticket that template ADR 0017 sent
            # to the backlog fits none, so it is never offered for a link (#636 review).
            fitting = tuple(n for n in candidates if _belongs_to(issue.branch, sprints[n]))
            if len(fitting) > 1:
                actions.append(ParentUnclear(number, milestone["title"], fitting))
            elif fitting:  # the one open sprint its branch fits, among any others (#1124)
                actions.append(LinkTicket(number, fitting[0], milestone["title"],
                                          issue.database_id))
    return actions


def _with_links(snapshot: Snapshot, links: list) -> Snapshot:
    """The snapshot as it is once the links are made: each ticket under its sprint."""
    added: dict = {}
    for link in links:
        added.setdefault(link.sprint, []).append(link.number)
    sprints = [replace(sprint, sub_issues=sprint.sub_issues + tuple(added.get(sprint.number, ())))
               for sprint in snapshot.sprints]
    tickets = dict(snapshot.tickets)
    for link in links:
        tickets[link.number] = snapshot.milestone_issues[link.number]
    return replace(snapshot, sprints=sprints, tickets=tickets)


def normalised_title(title: str) -> str:
    """A title compared for duplicates: without its Conventional Commit prefix, in lower case,
    with each run of other characters than letters and digits as one space."""
    return " ".join(re.sub(r"[\W_]+", " ", CONVENTIONAL_PREFIX.sub("", title or "")).lower()
                    .split())


def duplicates(snapshot: Snapshot) -> list:
    """A line for each duplicate candidate (#616): open tickets that name the same branch, open
    PRs from one branch of one repository (a fork's `patch-1` is another head than this
    repository's), and open tickets with equal normalised titles in one milestone. Long-lived
    heads (`dev`, the default branch, a prototype branch) open several PRs by design."""
    lines = []
    issues = work_issues(snapshot)
    by_branch: dict = {}
    for number, issue in issues.items():
        if issue.open and TICKET_MARKER in issue.body and issue.branch:
            by_branch.setdefault(issue.branch, []).append(number)
    for branch, numbers in sorted(by_branch.items()):
        if len(numbers) > 1:
            lines.append(f"Open tickets {', '.join(f'#{n}' for n in numbers)} name the same "
                         f"branch `{branch}`.")
    long_lived = {INTEGRATION_BRANCH, snapshot.integration_branch, "main",
                  snapshot.default_branch}
    by_head: dict = {}
    for pr in sorted(snapshot.prs, key=lambda pr: pr.number):
        if pr.state == "OPEN" and pr.head not in long_lived and not PROTOTYPE_BRANCH.match(pr.head):
            fork = pr.head_repo if pr.head_repo and pr.head_repo != snapshot.repo else ""
            by_head.setdefault(f"{fork}:{pr.head}" if fork else pr.head, []).append(pr)
    for head, prs in sorted(by_head.items()):
        if len(prs) > 1:
            tickets = sorted({t for t in (resolve_pr(pr, snapshot) for pr in prs) if t})
            named = f" (ticket {', '.join(f'#{t}' for t in tickets)})" if tickets else ""
            lines.append(f"Open PRs {', '.join(f'#{pr.number}' for pr in prs)} come from the "
                         f"same branch `{head}`{named}.")
    for milestone in snapshot.open_milestones:
        by_title: dict = {}
        for number in sorted(milestone.get("issues", ())):
            issue = issues.get(number)
            # Tickets only (#636 review): backlog issues without a branch line are not compared.
            ticket = issue is not None and issue.open and TICKET_MARKER in issue.body
            title = normalised_title(issue.title) if ticket else ""
            if title:
                by_title.setdefault(title, []).append(number)
        for title, numbers in by_title.items():
            if len(numbers) > 1:
                lines.append(f"Milestone {milestone['title']!r}: tickets "
                             f"{', '.join(f'#{n}' for n in numbers)} have the same title "
                             f"{title!r}.")
    return lines


def adoption_marker(repo: str, number: int) -> str:
    """The line an adopted ticket's body carries, naming the PR it was created for (#619)."""
    return f"<!-- project-sync: adopted-pr {repo}#{number} -->"


def orphan_prs(snapshot: Snapshot, adopt: bool) -> list:
    """An action for each orphan PR (#619): an open ticket PR in an open milestone that resolves
    to no issue (`resolve_pr`) and that no ticket's adoption marker names. With `adopt` it gets
    one ticket under its milestone's single open sprint; otherwise, and for a PR that continues
    an earlier PR (`Replaces #N` or the same head SHA, whose ticket carries over), a fork's PR,
    or a milestone without exactly one open sprint, the run names it and plans nothing."""
    actions: list = []
    milestones = {milestone["number"]: milestone for milestone in snapshot.open_milestones}
    sprints = {sprint.number: sprint for sprint in snapshot.sprints}
    integration = snapshot.integration_branch
    long_lived = {INTEGRATION_BRANCH, integration, "main", snapshot.default_branch}
    bodies = [issue.body for issue in {**snapshot.milestone_issues, **snapshot.tickets}.values()]
    for pr in sorted(snapshot.prs, key=lambda pr: pr.number):
        milestone = milestones.get(pr.milestone)
        if (pr.state != "OPEN" or milestone is None or pr.head in long_lived
                or not ticket_pr(pr, integration) or resolve_pr(pr, snapshot) is not None
                or any(adoption_marker(snapshot.repo, pr.number) in body for body in bodies)):
            continue
        title = milestone["title"]
        open_sprints = tuple(n for n in milestone.get("issues", ())
                             if n in sprints and sprints[n].open)
        earlier = _predecessors(pr, snapshot)
        reason = ""
        if earlier:
            reason = (f"it continues PR {', '.join(f'#{p.number}' for p in earlier)}, which "
                      "names no ticket: name the ticket in its body")
        elif not pr.head_repo or (snapshot.repo and pr.head_repo != snapshot.repo):
            origin = f"the fork {pr.head_repo}" if pr.head_repo else "an unknown repository"
            reason = f"it comes from {origin}: name a ticket in its body"
        elif len(open_sprints) != 1:
            listed = f" ({', '.join(f'#{n}' for n in open_sprints)})" if open_sprints else ""
            reason = (f"milestone {title!r} has {len(open_sprints)} open sprint issues{listed}: "
                      "name a ticket in its body")
        elif not adopt:
            reason = ("set project_sync_adopt_orphan_prs in .agents/config.json to give it a "
                      "ticket, or name one in its body")
        if reason:
            actions.append(OrphanPullRequest(pr.number, title, reason))
        else:
            actions.append(AdoptPullRequest(pr.number, pr.title, pr.head, pr.milestone, title,
                                            open_sprints[0], snapshot.repo))
    return actions


def ticket_pull_request(ticket: Issue, snapshot: Snapshot) -> str:
    """`#<n>` of the PR the ticket's board card names (#619): of its open or merged ticket PRs,
    a closing one before a `Refs #N` one, an open one before a merged one, then the newest; empty
    when it has none."""
    found = []
    for pr in snapshot.prs:
        if pr.state == "CLOSED" or not ticket_pr(pr, snapshot.integration_branch):
            continue
        relation = pr_relation(pr, ticket)
        if relation is None and resolve_pr(pr, snapshot) == ticket.number:
            relation = "closing"  # it continues an earlier PR of the ticket
        if relation is not None:
            found.append((relation == "closing", pr.state == "OPEN", pr.number))
    return f"#{max(found)[2]}" if found else ""


def plan(snapshot: Snapshot, board: Optional[dict] = None, *, adopt: bool = False,
         pr_field: bool = False) -> list:
    """Decides every change. Pure, so every rule is unit-tested.

    `board` maps ("Issue" | "PullRequest", number) to a BoardItem; None plans without the board
    (only closing sprints and milestones, and linking tickets). `adopt` gives each orphan PR a
    ticket (`project_sync_adopt_orphan_prs`), and `pr_field` says the board has the `Pull
    request` text field the ticket cards name their PR in (#619).
    """
    # Links come first, and the rest is planned as it will be once they are made.
    links = auto_parent(snapshot)
    snapshot = _with_links(snapshot, [a for a in links if isinstance(a, LinkTicket)])
    actions: list = list(links) + orphan_prs(snapshot, adopt)
    wanted: dict = {}  # number -> (status, node_id)
    closed_now: set = set()  # sprints and tickets this run closes
    moved: dict = {}  # number -> status, tickets this run moves to the backlog
    sprint_work = {sprint.number for sprint in snapshot.sprints} | set(snapshot.tickets)

    for sprint in snapshot.sprints:
        pr = sprint_pr(sprint, snapshot)
        integration = snapshot.integration_branch
        closing = None
        already_closed = False  # GitHub closed it on the sprint PR's merge (#749)
        if sprint.open and pr is not None and pr.state == "MERGED":
            if pr.base == integration:
                closing = (pr.number, "")
            else:
                prototype, reason = prototype_pr(pr, snapshot)
                if prototype is not None:
                    closing = (prototype.number, pr.base)
                elif reason:
                    actions.append(KeepSprintOpen(sprint.number, reason, integration))
        elif not sprint.open:
            merged = closed_by_merge(sprint, snapshot)
            if merged is not None:
                closing, already_closed = (merged.number, ""), True
        elsewhere = merged_elsewhere(sprint, snapshot) if sprint.open and pr is None else None
        if closing is not None:
            # Only a ticket a merged PR resolved closes with its sprint (#232); every other open
            # ticket leaves the sprint for the backlog first, so the sprint closes last (#262).
            open_tickets = left_open(sprint, snapshot) if already_closed else [
                n for n in sprint.sub_issues if n in snapshot.tickets and snapshot.tickets[n].open]
            resolved = tuple(n for n in open_tickets
                             if resolved_by_merge(snapshot.tickets[n], sprint, snapshot))
            for number in open_tickets:
                if number not in resolved:
                    ticket = snapshot.tickets[number]
                    item = (board or {}).get(("Issue", number))
                    actions.append(MoveToBacklog(
                        number, sprint.number, "no merged PR closes it", ticket.node_id,
                        sprint.node_id, item.item_id if item else None,
                        item.status if item else None, board is not None))
                    moved[number] = "Backlog"
            if resolved or not already_closed:
                actions.append(CloseSprint(sprint.number, closing[0], resolved, closing[1],
                                           integration, already_closed))
            closed_now.update(resolved + (sprint.number,))
            continue  # closing moves it and its resolved tickets to Done
        if elsewhere is not None:
            # Its work merged where the sync does not look: the sprint keeps its status, which
            # would otherwise fall back to Ready once its branch is deleted (#551).
            actions.append(SprintMergedElsewhere(sprint.number, elsewhere.number,
                                                 elsewhere.base, integration))
        else:
            wanted[sprint.number] = (sprint_status(sprint, snapshot), sprint.node_id)
        for number in sprint.sub_issues:
            ticket = snapshot.tickets.get(number)
            if ticket is not None:
                wanted[number] = (ticket_status(ticket, snapshot), ticket.node_id)

    # Work outside a sprint is planned through a milestone and follows the ticket rules.
    standalone = {number: issue for number, issue in snapshot.milestone_issues.items()
                  if number not in sprint_work and SPRINT_LABEL not in issue.labels}
    for number, issue in standalone.items():
        status, naming = reported_status(issue, snapshot)
        wanted[number] = (status, issue.node_id)
        # A reported issue whose every ticket was dropped stays open: the run names it (#754).
        if issue.open and naming and all(ticket.not_planned for ticket in naming):
            actions.append(ResolversNotPlanned(number, tuple(t.number for t in naming)))
    # The release PR from the integration branch into the default branch completes the release
    # issue (#424); with one branch, the sprint PR into it does (#551).
    shipped = shipped_by_release(snapshot)
    for number in shipped:
        if number in wanted and wanted[number][0] != "Done":
            wanted[number] = ("Integrated", wanted[number][1])

    if board is not None:
        for number, (status, node_id) in sorted(wanted.items()):
            item = board.get(("Issue", number))
            if item is None:
                if status != "Done":
                    actions.append(SetStatus(number, status, None, None, node_id))
            elif item.status != status:
                actions.append(SetStatus(number, status, item.status, item.item_id, node_id))
        # The card names its PR (#619); PRs themselves are never added as rows of their own.
        for number in sorted(wanted) if pr_field else ():
            issue = snapshot.tickets.get(number) or snapshot.milestone_issues.get(number)
            item = board.get(("Issue", number))
            if issue is None or item is None or SPRINT_LABEL in issue.labels:
                continue
            value = ticket_pull_request(issue, snapshot)
            if value and (item.pull_request or "") != value:
                actions.append(SetPullRequest(number, item.item_id, value, item.pull_request))
        for pr in snapshot.prs:
            item = board.get(("PullRequest", pr.number))
            if item is not None and item.status != pull_request_status(pr):
                actions.append(SetStatus(pr.number, pull_request_status(pr), item.status,
                                         item.item_id))

    # A release ships its patch sprints: they close with their tickets, after them.
    patch_sprints = {sprint.number: sprint for sprint in snapshot.sprints
                     if sprint.open and not sprint.branch}
    patch_work = set(patch_sprints) | {number for sprint in patch_sprints.values()
                                       for number in sprint.sub_issues
                                       if number in snapshot.tickets}
    # A closed sprint's open ticket is its release issue, linked after the sprint PR merged.
    # It ships only when its work is in `dev`: an abandoned sprint's tickets did not.
    late_tickets, late_causes = set(), {}
    for sprint in snapshot.sprints:
        for number in sprint.sub_issues if not sprint.open else ():
            if number not in snapshot.tickets:
                continue
            in_dev, cause = ticket_in_dev(snapshot.tickets[number], sprint, snapshot)
            if in_dev:
                late_tickets.add(number)
            elif cause:
                late_causes[number] = cause
    for milestone in snapshot.open_milestones:
        version = milestone_version(milestone["title"])
        if version in snapshot.unreachable and version not in snapshot.releases:
            actions.append(ReleaseNotOnDefaultBranch(milestone["number"], milestone["title"],
                                                     version, snapshot.default_branch))
            continue
        if version is None or version not in snapshot.releases:
            continue
        numbers = list(milestone.get("issues", ()))
        ordered = [n for number in numbers if number in patch_sprints
                   for n in patch_sprints[number].sub_issues if n in snapshot.tickets]
        ordered += [n for n in numbers if n not in patch_sprints]
        ordered += [n for n in numbers if n in patch_sprints]
        released, unfinished, causes = [], [], []

        def status_of(number: int, issue: Issue) -> str:
            return (wanted[number][0] if number in wanted else moved.get(number)
                    or sprint_status(issue, snapshot))

        for number in dict.fromkeys(ordered):
            issue = snapshot.milestone_issues.get(number) or snapshot.tickets.get(number)
            if issue is None or not issue.open or number in closed_now:
                continue
            status = status_of(number, issue)
            if (number in standalone or number in patch_work or number in late_tickets
                    or number in shipped) and status == "Integrated":
                released.append(number)
            else:
                unfinished.append(f"#{number} ({status})")
                if number in late_causes and status == "Integrated":
                    causes.append(f"#{number}: {late_causes[number]}")
        # A hotfix closes only once its back-merge into `dev` is Integrated (template ADR 0043).
        back_merges = back_merge_issues(milestone, version, snapshot)
        missing = back_merges == []
        if back_merges is not None:
            waiting = []
            for number in back_merges:
                issue = snapshot.milestone_issues.get(number) or snapshot.tickets.get(number)
                if issue.open and status_of(number, issue) != "Integrated":
                    waiting.append(f"#{number} ({status_of(number, issue)})")
            if waiting or missing:
                actions.append(BackMergePending(milestone["number"], milestone["title"],
                                                version, ", ".join(waiting),
                                                snapshot.integration_branch))
        if unfinished or missing:
            reasons = []
            if unfinished:
                reason = (f"{', '.join(unfinished)} {'is' if len(unfinished) == 1 else 'are'} "
                          f"still open")
                if causes:
                    reason += f" ({'; '.join(causes)})"
                reasons.append(reason)
            if missing:
                reasons.append("it holds no back-merge issue (template ADR 0043)")
            actions.append(KeepMilestoneOpen(milestone["number"], milestone["title"],
                                             "; ".join(reasons)))
        else:
            actions.append(CloseMilestone(milestone["number"], milestone["title"],
                                          tuple(released), version))
    return actions


def remove_sub_issue_query(parent_node_id: str, node_id: str) -> str:
    """The GraphQL mutation printed for a local run that removes a sub-issue link."""
    return (f'query=mutation {{ removeSubIssue(input: {{issueId: "{parent_node_id}", '
            f'subIssueId: "{node_id}"}}) {{ issue {{ number }} }} }}')


def close_comment(pr_number: int, prototype: str = "", branch: str = INTEGRATION_BRANCH) -> str:
    if prototype:
        return f"Completed: prototype PR #{pr_number} merged `{prototype}` into `{branch}`."
    return f"Completed: sprint PR #{pr_number} was merged into `{branch}`."


def adoption_body(action: AdoptPullRequest) -> str:
    """The body of the ticket an orphan PR gets: the marker, the branch line, and why."""
    return (f"{adoption_marker(action.repo, action.number)}\n"
            f"{TICKET_MARKER} `{action.head}`\n\n"
            f"The board sync created this ticket for PR #{action.number}, which named no ticket "
            "(`project_sync_adopt_orphan_prs`, template ADR 0060). Add its context and "
            "acceptance criteria.\n")


def adoption_comment(action: AdoptPullRequest, number: int) -> str:
    return (f"The board sync adopted this PR: ticket #{number} tracks it under sprint "
            f"#{action.sprint}, since the PR named no ticket (template ADR 0060). Name it in "
            f"the body with `Closes #{number}`.")


def execute(actions: list, gh, apply: bool, close_merged: bool) -> list:
    """Prints each change and applies it when asked. Returns the lines printed."""
    lines = []

    def say(line):
        lines.append(line)
        print(line)

    for action in actions:
        if isinstance(action, LinkTicket):
            where = f"under sprint #{action.sprint} (milestone {action.milestone!r})"
            if apply:
                gh.add_sub_issue(action.sprint, action.database_id)
                say(f"#{action.number}: linked {where}")
            else:
                say(f"#{action.number}: link {where}")
                path = f"repos/{{owner}}/{{repo}}/issues/{action.sprint}/sub_issues"
                say("  " + shlex.join(["gh", "api", "-X", "POST", path,
                                       "-F", f"sub_issue_id={action.database_id}"]))
        elif isinstance(action, ParentUnclear):
            sprints = ", ".join(f"#{n}" for n in action.candidates)
            say(f"#{action.number}: not linked: milestone {action.milestone!r} has several open "
                f"sprint issues, and its branch fits {sprints}; the Lead links it under the "
                "sprint it was planned into with `scripts/sprint_issues.py`, and a ticket "
                "returned to the backlog stays unlinked (template ADR 0017)")
        elif isinstance(action, AdoptPullRequest):
            where = f"under sprint #{action.sprint} (milestone {action.milestone_title!r})"
            if not apply:
                say(f"PR #{action.number}: adopt: create its ticket {where}")
                continue
            # A fresh read just before the write: a run planned from an older snapshot finds
            # the ticket another run created since, and creates no second one.
            found = gh.adopted_ticket(action.milestone, action.number, action.head)
            if found is not None:
                say(f"PR #{action.number}: already adopted by #{found}")
                continue
            number, database_id = gh.create_issue(action.title or f"PR #{action.number}",
                                                  adoption_body(action), action.milestone)
            gh.add_sub_issue(action.sprint, database_id)
            gh.comment(action.number, adoption_comment(action, number))
            say(f"PR #{action.number}: adopted by #{number} {where}")
        elif isinstance(action, ResolversNotPlanned):
            prefix = "::warning::" if "GITHUB_ACTIONS" in os.environ else "Warning: "
            tickets = ", ".join(f"#{n}" for n in action.tickets)
            say(f"{prefix}#{action.number}: every ticket naming it on a **Resolves**: line "
                f"({tickets}) was closed as not planned, so it stays open: plan a ticket for "
                "it, or close it by hand (#754)")
        elif isinstance(action, OrphanPullRequest):
            say(f"PR #{action.number}: no ticket in milestone {action.milestone!r}: "
                f"{action.reason}")
        elif isinstance(action, SetPullRequest):
            say(f"#{action.number}: Pull request {action.before or 'empty'} -> {action.value}")
            if apply:
                gh.set_pull_request(action.item_id, action.value)
        elif isinstance(action, SetStatus):
            if apply:
                # The board's item listing lags about a minute after an add, so say "added".
                before = action.before or "added to the board"
                say(f"#{action.number}: {before} -> {action.status}")
                item_id = action.item_id or gh.add_item(action.node_id)
                gh.set_status(item_id, action.status)
            else:
                before = action.before or "not on the board"
                note = "" if action.before else (
                    "  (if just added, the board listing may lag about a minute)")
                say(f"#{action.number}: {before} -> {action.status}{note}")
        elif isinstance(action, CloseSprint):
            comment = close_comment(action.pr_number, action.prototype, action.branch)
            # A sprint GitHub closed on the merge keeps its state: only its tickets close (#749).
            numbers = list(action.tickets) + ([] if action.sprint_closed else [action.sprint])
            merged = (f"prototype PR #{action.pr_number} merged `{action.prototype}` into"
                      if action.prototype else f"PR #{action.pr_number} merged into")
            closed = " and closed it" if action.sprint_closed else ""
            say(f"Sprint #{action.sprint}: {merged} `{action.branch}`{closed}; "
                f"close {', '.join(f'#{n}' for n in numbers)}")
            for number in numbers:
                if apply and close_merged:
                    gh.close_issue(number, comment)
                else:
                    say("  " + shlex.join(["gh", "issue", "close", str(number),
                                     "--comment", comment]))
        elif isinstance(action, MoveToBacklog):
            say(f"#{action.number} moved to the backlog: {action.reason}")
            write = apply and close_merged
            if write:
                gh.remove_sub_issue(action.sprint_node_id, action.node_id)
            else:
                say("  " + shlex.join(["gh", "api", "graphql", "-f",
                                       remove_sub_issue_query(action.sprint_node_id,
                                                              action.node_id)]))
            if action.board and action.before != "Backlog":
                before = action.before or ("added to the board" if write
                                           else "not on the board")
                say(f"#{action.number}: {before} -> Backlog")
                if write:
                    gh.set_status(action.item_id or gh.add_item(action.node_id), "Backlog")
        elif isinstance(action, KeepSprintOpen):
            say(f"Sprint #{action.sprint}: not closed: {action.reason}; close it by hand once "
                f"its work is in `{action.branch}`")
        elif isinstance(action, SprintMergedElsewhere):
            say(f"Sprint #{action.sprint}: not closed: PR #{action.pr_number} merged into "
                f"`{action.base}`, which is neither the integration branch `{action.branch}` nor "
                f"a prototype branch; set integration_branch in .agents/config.json to the branch "
                f"sprints merge into (template ADR 0010), or close it by hand")
        elif isinstance(action, ReleaseNotOnDefaultBranch):
            say(f"Milestone {action.title!r}: tagged {action.release} but not yet on "
                f"{action.branch}")
        elif isinstance(action, BackMergePending):
            prefix = "::warning::" if "GITHUB_ACTIONS" in os.environ else "Warning: "
            waiting = (f"its back-merge into `{action.branch}` has not merged: "
                       f"{action.issues}" if action.issues else "it holds no back-merge issue")
            say(f"{prefix}Milestone {action.title!r}: hotfix {action.release} released but "
                f"{waiting}")
        elif isinstance(action, KeepMilestoneOpen):
            say(f"Milestone {action.title!r}: released but kept open: {action.reason}")
        elif isinstance(action, CloseMilestone):
            closes = "".join(f", #{n}" for n in action.issues)
            say(f"Milestone {action.title!r}: released; close it{closes}")
            comment = f"Completed: released in {action.release}."
            for number in action.issues:
                if apply and close_merged:
                    gh.close_issue(number, comment)
                else:
                    say("  " + shlex.join(["gh", "issue", "close", str(number),
                                         "--comment", comment]))
            if apply and close_merged:
                gh.close_milestone(action.number)
            else:
                say("  " + shlex.join(["gh", "api", "-X", "PATCH",
                                     f"repos/{{owner}}/{{repo}}/milestones/{action.number}",
                                     "-f", "state=closed"]))
    return lines


# ─── GitHub ───────────────────────────────────────────────────────────────────

def _page(connection: dict) -> tuple:
    info = connection["pageInfo"]
    return connection["nodes"], (info["endCursor"] if info["hasNextPage"] else None)


class GitHub:
    """The subset of the GitHub GraphQL and REST APIs the sync needs. Reads are batched."""

    def __init__(self, repo: str, token: str, project_token: Optional[str] = None,
                 project_owner: str = "", project_number: int = 0, *,
                 integration: Optional[str] = None):
        self.repo = repo
        self.owner, self.name = repo.split("/")
        self.token = token
        self.project_token = project_token
        self.project_owner = project_owner
        self.project_number = project_number
        self.integration = integration  # the configured integration branch, None when unset
        self._project = None
        self._pull_request_field: Optional[str] = None

    # Transient failures are retried on idempotent requests only (#425).
    ATTEMPTS = 3
    BACKOFF = 1.0  # seconds before the second attempt; doubled for each later one
    sleep = staticmethod(time.sleep)

    @staticmethod
    def _transient(error: Exception) -> bool:
        if isinstance(error, urllib.error.HTTPError):
            return error.code in (502, 503, 504)
        if isinstance(error, urllib.error.URLError):
            return isinstance(error.reason, (TimeoutError, ConnectionError))
        # IncompleteRead is an HTTPException, not an OSError; a timeout or a dropped
        # connection is an OSError.
        return isinstance(error, (http.client.HTTPException, TimeoutError, ConnectionError))

    def _request(self, method: str, path: str, token: str, payload=None,
                 idempotent: Optional[bool] = None):
        if idempotent is None:
            idempotent = method == "GET"
        attempts = self.ATTEMPTS if idempotent else 1
        for attempt in range(1, attempts + 1):
            try:
                return self._send(method, path, token, payload)
            except _Transport as failure:
                if attempt == attempts or not self._transient(failure.error):
                    raise failure.final from failure.error
                delay = self.BACKOFF * 2 ** (attempt - 1)
                print(f"{failure.final}; retrying in {delay:g}s "
                      f"(attempt {attempt + 1} of {attempts})", file=sys.stderr)
                self.sleep(delay)

    def _send(self, method: str, path: str, token: str, payload):
        url = f"https://api.github.com{path}"
        data = json.dumps(payload).encode() if payload is not None else None
        request = urllib.request.Request(url, data=data, method=method, headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        })
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                body = response.read()
        except urllib.error.HTTPError as error:
            detail = error.read().decode(errors="replace")
            raise _Transport(error, SyncError(
                f"{method} {path} failed: HTTP {error.code}: {detail}")) from error
        except urllib.error.URLError as error:
            raise _Transport(error, SyncError(f"{method} {path} failed: {error.reason}")) from error
        except (OSError, http.client.HTTPException) as error:
            # timeouts, dropped connections, and a body cut short (IncompleteRead)
            raise _Transport(error, SyncError(
                f"{method} {path} failed: {error!r}")) from error
        try:
            return json.loads(body) if body else None
        except json.JSONDecodeError as error:
            raise SyncError(f"{method} {path} returned a body that is not JSON: "
                            f"{body[:200]!r}") from error

    def _graphql(self, query: str, token: Optional[str] = None, *, idempotent: bool = False,
                 **variables):
        # Fail closed: a call is attempted once unless its site marks it idempotent (a
        # read query). A mutation may have applied before the connection dropped. As a
        # guard, a document containing the token `mutation` anywhere is attempted once
        # even when marked, so a mislabelled call cannot double-apply.
        if idempotent and re.search(r"\bmutation\b", query):
            idempotent = False
        result = self._request("POST", "/graphql", token or self.token,
                               {"query": query, "variables": variables},
                               idempotent=idempotent)
        if result.get("errors"):
            raise SyncError(f"GraphQL error: {result['errors']}")
        return result["data"]

    def _repository(self, query: str, connection: str, **variables) -> list:
        nodes, cursor = [], None
        while True:
            data = self._graphql(query, idempotent=True, owner=self.owner, name=self.name,
                                 cursor=cursor, **variables)
            page, cursor = _page(data["repository"][connection])
            nodes.extend(page)
            if cursor is None:
                return nodes

    def snapshot(self) -> Snapshot:
        issue_fields = ("number state stateReason body id title databaseId "
                        "labels(first: 30) { nodes { name } } "
                        "parent { number repository { nameWithOwner } }")
        sprint_nodes = self._repository(
            f"""query($owner: String!, $name: String!, $cursor: String, $label: String!) {{
              repository(owner: $owner, name: $name) {{
                issues(first: 50, after: $cursor, labels: [$label]) {{
                  pageInfo {{ hasNextPage endCursor }}
                  nodes {{ {issue_fields}
                    subIssues(first: 100) {{ nodes {{ {issue_fields}
                      repository {{ nameWithOwner }} }} }} }} }} }} }}""",
            "issues", label=SPRINT_LABEL)
        sprints, tickets = [], {}
        for node in sprint_nodes:
            subs = []
            for sub in node["subIssues"]["nodes"]:
                repo = sub["repository"]["nameWithOwner"]
                if repo != self.repo:
                    # Tickets are keyed by number: another repository's #N is not this one's.
                    print(f"Sprint #{node['number']}: skipping sub-issue {repo}#{sub['number']} "
                          "from another repository.")
                    continue
                subs.append(_issue(sub))
            sprints.append(_issue(node, tuple(sub.number for sub in subs)))
            tickets.update((sub.number, sub) for sub in subs)
        prs = [PullRequest(n["number"], n["state"], n["baseRefName"], n["headRefName"],
                           n["body"] or "", n["isDraft"], n.get("mergedAt"),
                           n.get("headRefOid") or "", n.get("title") or "",
                           (n.get("milestone") or {}).get("number"),
                           (n.get("headRepository") or {}).get("nameWithOwner") or "")
               for n in self._repository(
                   """query($owner: String!, $name: String!, $cursor: String) {
                     repository(owner: $owner, name: $name) {
                       pullRequests(first: 100, after: $cursor) {
                         pageInfo { hasNextPage endCursor }
                         nodes { number state baseRefName headRefName body isDraft
                                 mergedAt headRefOid title milestone { number }
                                 headRepository { nameWithOwner } } } } }""",
                   "pullRequests")]
        branches = frozenset(n["name"] for n in self._repository(
            """query($owner: String!, $name: String!, $cursor: String) {
              repository(owner: $owner, name: $name) {
                refs(refPrefix: "refs/heads/", first: 100, after: $cursor) {
                  pageInfo { hasNextPage endCursor } nodes { name } } } }""",
            "refs"))
        milestone_issues = {}
        milestones = []
        for node in self._repository(
                f"""query($owner: String!, $name: String!, $cursor: String) {{
                  repository(owner: $owner, name: $name) {{
                    milestones(first: 50, after: $cursor, states: [OPEN]) {{
                      pageInfo {{ hasNextPage endCursor }}
                      nodes {{ number title
                        issues(first: 100) {{ nodes {{ {issue_fields} }} }} }} }} }} }}""",
                "milestones"):
            issues = [_issue(issue) for issue in node["issues"]["nodes"]]
            milestone_issues.update((issue.number, issue) for issue in issues)
            milestones.append({"number": node["number"], "title": node["title"],
                               "issues": [issue.number for issue in issues]})
        releases = frozenset(n["tagName"] for n in self._repository(
            """query($owner: String!, $name: String!, $cursor: String) {
              repository(owner: $owner, name: $name) {
                releases(first: 100, after: $cursor) {
                  pageInfo { hasNextPage endCursor } nodes { tagName isDraft } } } }""",
            "releases") if not n["isDraft"])
        # A pushed `vX.Y.Z` tag is a release too, with or without its GitHub Release yet.
        releases |= frozenset(n["name"] for n in self._repository(
            """query($owner: String!, $name: String!, $cursor: String) {
              repository(owner: $owner, name: $name) {
                refs(refPrefix: "refs/tags/", first: 100, after: $cursor) {
                  pageInfo { hasNextPage endCursor } nodes { name } } } }""",
            "refs") if RELEASE_TAG.match(n["name"]))
        # A release counts only once the default branch holds it (template ADR 0033). Only the
        # tags open milestones name are checked: one compare per release.
        candidates = sorted(releases & {milestone_version(m["title"]) for m in milestones})
        default_branch, reached = "", set()
        integration = self.integration or INTEGRATION_BRANCH
        if needs_default_branch(self.integration, branches):
            # A repository that sets no integration branch and has no `dev` merges sprints into
            # its default branch (#551): that branch integrates and releases.
            default_branch = self.default_branch()
            print(f"Integration branch `{integration}` does not exist; using the default branch "
                  f"`{default_branch}`.")
            integration = default_branch
        if candidates:
            default_branch = default_branch or self.default_branch()
            reached = {tag for tag in candidates if self.on_branch(tag, default_branch)}
        snap = Snapshot(sprints, tickets, prs, branches, milestones, frozenset(reached),
                        milestone_issues, default_branch, frozenset(candidates) - reached,
                        integration, self.repo)
        # A closed sprint whose merged sprint PR names it, with tickets still open, closes
        # them when the integration branch is the default branch (#749): only then is it read.
        if not default_branch and any(closing_sprint_pr(sprint, snap) and left_open(sprint, snap)
                                      for sprint in sprints):
            snap.default_branch = self.default_branch()
        return snap

    def default_branch(self) -> str:
        data = self._graphql(
            """query($owner: String!, $name: String!) {
              repository(owner: $owner, name: $name) { defaultBranchRef { name } } }""",
            idempotent=True, owner=self.owner, name=self.name)
        name = ((data.get("repository") or {}).get("defaultBranchRef") or {}).get("name")
        if not name:
            raise SyncError(f"{self.repo} has no default branch, so no release can be checked.")
        return name

    def on_branch(self, tag: str, branch: str) -> bool:
        """Whether the tag's commit is reachable from the branch: the tag is behind the branch,
        or identical to it. The tag is named in full (`refs/tags/`), so a branch of the same
        name is not compared instead. A read, so a transient failure is retried."""
        path = (f"/repos/{self.repo}/compare/{urllib.parse.quote(branch, safe='/')}..."
                f"refs/tags/{urllib.parse.quote(tag, safe='')}?per_page=1")
        result = self._request("GET", path, self.token, idempotent=True)
        status = (result or {}).get("status")
        if status not in ("ahead", "behind", "diverged", "identical"):
            raise SyncError(f"GET {path} returned no comparison status: {status!r}")
        return status in ("behind", "identical")

    def _project_fields(self) -> tuple:
        if self._project is None:
            # Projects belong to a user or an organization; each fragment applies to one.
            project_fields = """projectV2(number: $number) {
                    id
                    field(name: "Status") { ... on ProjectV2SingleSelectField {
                      id options { id name } } }
                    fields(first: 100) { nodes {
                      ... on ProjectV2Field { id name dataType } } } }"""
            data = self._graphql(
                f"""query($owner: String!, $number: Int!) {{
                  repositoryOwner(login: $owner) {{
                    ... on User {{ {project_fields} }}
                    ... on Organization {{ {project_fields} }} }} }}""",
                self.project_token, idempotent=True, owner=self.project_owner,
                number=self.project_number)
            project = (data.get("repositoryOwner") or {}).get("projectV2")
            if project is None:
                raise SyncError(
                    f"{self.project_owner} has no project number {self.project_number}, or "
                    "the token cannot read it (it needs the `project` scope).")
            status = project.get("field")
            if status is None:
                raise SyncError(
                    f"Project {self.project_number} has no single-select Status field; add one "
                    f"with the options {', '.join(STATUSES)}.")
            options = {o["name"]: o["id"] for o in status["options"]}
            missing = [s for s in STATUSES if s not in options]
            if missing:
                raise SyncError(f"The Status field lacks the options {', '.join(missing)}.")
            self._project = (project["id"], status["id"], options)
            # Listed, not named: GitHub answers `field(name:)` for an absent field with a
            # NOT_FOUND error, not null (#680). The rule is project_board.py's: a TEXT field
            # named exactly `Pull request`, as in its BOARD_QUERY (first 100).
            self._pull_request_field = next(
                (f["id"] for f in ((project.get("fields") or {}).get("nodes") or ())
                 if f.get("name") == "Pull request" and f.get("dataType") == "TEXT"), None)
        return self._project

    def pull_request_field(self) -> Optional[str]:
        """The id of the board's `Pull request` text field, or None when it has none (#619)."""
        self._project_fields()
        return self._pull_request_field

    def board(self, query: Optional[str] = "-status:Done") -> dict:
        """("Issue" | "PullRequest", number) -> BoardItem, for this repository's items.

        By default, filters with `query: "-status:Done"` to paginate only active items (<100 cards)
        instead of full historical traversal of closed/done cards (>1,700 items).
        Pass `query=None` for an unfiltered traversal.
        """
        project_id = self._project_fields()[0]
        items, cursor = {}, None
        listed = readable = drafts = repo_readable = 0
        while True:
            if query:
                data = self._graphql(
                    """query($project: ID!, $cursor: String, $query_filter: String) {
                      node(id: $project) { ... on ProjectV2 {
                        items(first: 100, after: $cursor, query: $query_filter) {
                          pageInfo { hasNextPage endCursor }
                          nodes { id type
                            status: fieldValueByName(name: "Status") {
                              ... on ProjectV2ItemFieldSingleSelectValue { name } }
                            pullRequest: fieldValueByName(name: "Pull request") {
                              ... on ProjectV2ItemFieldTextValue { text } }
                            content {
                              ... on Issue { __typename number repository { nameWithOwner } }
                              ... on PullRequest { __typename number repository { nameWithOwner } }
                            } } } } } }""",
                    self.project_token, idempotent=True, project=project_id, cursor=cursor,
                    query_filter=query)
            else:
                data = self._graphql(
                    """query($project: ID!, $cursor: String) {
                      node(id: $project) { ... on ProjectV2 {
                        items(first: 100, after: $cursor) {
                          pageInfo { hasNextPage endCursor }
                          nodes { id type
                            status: fieldValueByName(name: "Status") {
                              ... on ProjectV2ItemFieldSingleSelectValue { name } }
                            pullRequest: fieldValueByName(name: "Pull request") {
                              ... on ProjectV2ItemFieldTextValue { text } }
                            content {
                              ... on Issue { __typename number repository { nameWithOwner } }
                              ... on PullRequest { __typename number repository { nameWithOwner } }
                            } } } } } }""",
                    self.project_token, idempotent=True, project=project_id, cursor=cursor)
            page, cursor = _page(data["node"]["items"])
            for node in page:
                listed += 1
                content = node.get("content") or {}
                # A draft is readable but belongs to no repository, and its content is empty.
                if node.get("type") == "DRAFT_ISSUE":
                    drafts += 1
                    readable += 1
                elif content.get("repository", {}).get("nameWithOwner"):
                    repo_readable += 1
                    readable += 1
                if content.get("repository", {}).get("nameWithOwner") == self.repo:
                    items[(content["__typename"], content["number"])] = BoardItem(
                        node["id"], (node.get("status") or {}).get("name"),
                        (node.get("pullRequest") or {}).get("text"))
            if cursor is None:
                break
        self.board_counts = (listed, readable, len(items))
        # Items without readable content cannot be told from other repositories' items, so
        # every issue would look missing. Items that are readable but all belong to other
        # repositories are legitimate (a new repository on a shared board), so only the
        # first case stops the run.
        if listed > drafts and not repo_readable:
            raise SyncError(
                f"The board lists {listed - drafts} item(s) besides drafts but none has readable "
                "content: the project token most likely cannot read the board's items (it needs access to the "
                "project and to this repository). No change was planned.")
        return items

    def add_item(self, node_id: str) -> str:
        project_id = self._project_fields()[0]
        data = self._graphql(
            """mutation($project: ID!, $content: ID!) {
              addProjectV2ItemById(input: {projectId: $project, contentId: $content}) {
                item { id } } }""",
            self.project_token, project=project_id, content=node_id)
        return data["addProjectV2ItemById"]["item"]["id"]

    def set_status(self, item_id: str, status: str) -> None:
        project_id, field_id, options = self._project_fields()
        self._graphql(
            """mutation($project: ID!, $item: ID!, $field: ID!, $option: String!) {
              updateProjectV2ItemFieldValue(input: {projectId: $project, itemId: $item,
                fieldId: $field, value: {singleSelectOptionId: $option}}) {
                projectV2Item { id } } }""",
            self.project_token, project=project_id, item=item_id, field=field_id,
            option=options[status])

    def close_issue(self, number: int, comment: str) -> None:
        self._request("POST", f"/repos/{self.repo}/issues/{number}/comments", self.token,
                      {"body": comment})
        self._request("PATCH", f"/repos/{self.repo}/issues/{number}", self.token,
                      {"state": "closed", "state_reason": "completed"})

    def remove_sub_issue(self, parent_node_id: str, node_id: str) -> None:
        self._graphql(
            """mutation($parent: ID!, $child: ID!) {
              removeSubIssue(input: {issueId: $parent, subIssueId: $child}) {
                issue { number } } }""",
            parent=parent_node_id, child=node_id)

    def close_milestone(self, number: int) -> None:
        self._request("PATCH", f"/repos/{self.repo}/milestones/{number}", self.token,
                      {"state": "closed"})

    def add_sub_issue(self, sprint: int, database_id: int) -> None:
        """Links a ticket under a sprint issue with the REST sub-issue API, as
        `scripts/sprint_issues.py` does: the ticket by its database id, not its number."""
        self._request("POST", f"/repos/{self.repo}/issues/{sprint}/sub_issues", self.token,
                      {"sub_issue_id": database_id})

    def set_pull_request(self, item_id: str, text: str) -> None:
        project_id = self._project_fields()[0]
        self._graphql(
            """mutation($project: ID!, $item: ID!, $field: ID!, $text: String!) {
              updateProjectV2ItemFieldValue(input: {projectId: $project, itemId: $item,
                fieldId: $field, value: {text: $text}}) { projectV2Item { id } } }""",
            self.project_token, project=project_id, item=item_id,
            field=self.pull_request_field(), text=text)

    def adopted_ticket(self, milestone: int, pr_number: int, head: str) -> Optional[int]:
        """The lowest-numbered issue of the milestone, open or closed, whose body carries the
        PR's adoption marker or names its head on a `**Ticket branch**:` line (#619). A REST
        read, not the search index, so it sees an issue created moments before."""
        marker, found, page = adoption_marker(self.repo, pr_number), [], 1
        while True:
            listed = self._request(
                "GET", f"/repos/{self.repo}/issues?milestone={milestone}&state=all"
                       f"&per_page=100&page={page}", self.token, idempotent=True) or []
            for item in listed:
                body = item.get("body") or ""
                if "pull_request" not in item and (
                        marker in body or (TICKET_MARKER in body and branch_line(body) == head)):
                    found.append(item["number"])
            if len(listed) < 100:
                return min(found) if found else None
            page += 1

    def create_issue(self, title: str, body: str, milestone: int) -> tuple:
        """Creates an issue in the milestone: (its number, its REST id)."""
        created = self._request("POST", f"/repos/{self.repo}/issues", self.token,
                                {"title": title, "body": body, "milestone": milestone})
        return created["number"], created["id"]

    def comment(self, number: int, body: str) -> None:
        self._request("POST", f"/repos/{self.repo}/issues/{number}/comments", self.token,
                      {"body": body})


def _issue(node: dict, sub_issues: tuple = ()) -> Issue:
    parent = node.get("parent") or {}
    return Issue(node["number"], node["state"],
                 frozenset(label["name"] for label in node["labels"]["nodes"]),
                 node["body"] or "", sub_issues, node["id"], node.get("title") or "",
                 (f"{parent['repository']['nameWithOwner']}#{parent['number']}"
                  if parent else ""),
                 node.get("databaseId") or 0, node.get("stateReason") or "")


# ─── Entry point ──────────────────────────────────────────────────────────────

def project_number(config_path: str = ".agents/config.json") -> int:
    """The project board number, from the repository's agent configuration."""
    try:
        with open(config_path, encoding="utf-8") as handle:
            return int(json.load(handle)["github_project_number"])
    except (OSError, KeyError, TypeError, ValueError) as error:
        raise SyncError(f"{config_path} has no valid github_project_number.") from error


def integration_branch(config_path: str = ".agents/config.json") -> Optional[str]:
    """The branch sprint PRs merge into: `integration_branch` from the repository's agent
    configuration, None when the file or the key is absent, null, or empty, which means `dev`, or the default
    branch in a repository without `dev` (#551)."""
    try:
        with open(config_path, encoding="utf-8") as handle:
            config = json.load(handle)
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as error:
        raise SyncError(f"{config_path} could not be read: {error}") from error
    if not isinstance(config, dict) or config.get("integration_branch") in (None, ""):
        return None
    value = config["integration_branch"]
    if not isinstance(value, str) or not BRANCH_NAME.fullmatch(value):
        raise SyncError(f"integration_branch in {config_path} must be a branch name, such as "
                        f"dev or main, got {json.dumps(value)}.")
    return value


def workflow_branches(path: str = WORKFLOW_PATH) -> Optional[list]:
    """The `branches` filter of the workflow's `pull_request_target` trigger, as the component
    and the installer write it (`branches: [dev, 'feat/sprint-*']`, or a block list). None when
    the file is absent or the trigger has no filter (#749). A file that exists but cannot be
    read prints a warning and gives None too: the check only warns, so it never stops the
    run (#754)."""
    try:
        with open(path, encoding="utf-8") as handle:
            lines = handle.read().splitlines()
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError) as error:
        prefix = "::warning::" if "GITHUB_ACTIONS" in os.environ else "Warning: "
        print(f"{prefix}{path} could not be read ({error}), so its pull_request_target "
              "branches filter was not checked against the integration branch.")
        return None

    def indent(line: str) -> int:
        return len(line) - len(line.lstrip())

    start = next((i for i, line in enumerate(lines)
                  if line.strip() == "pull_request_target:"), None)
    if start is None:
        return None
    block = []
    for line in lines[start + 1:]:
        if line.strip() and not line.lstrip().startswith("#") \
                and indent(line) <= indent(lines[start]):
            break
        block.append(line)
    for index, line in enumerate(block):
        key, _, value = line.strip().partition(":")
        if key != "branches":
            continue
        value = value.split(" #")[0].strip()
        if value.startswith("[") and value.endswith("]"):
            items = value[1:-1].split(",")
        elif value:
            items = [value]
        else:
            items = []
            for entry in block[index + 1:]:
                if not entry.strip().startswith("- "):
                    break
                items.append(entry.strip()[2:].split(" #")[0])
        return [item.strip().strip("'\"") for item in items if item.strip()]
    return None


def filter_drift(configured: Optional[str], path: str = WORKFLOW_PATH) -> Optional[str]:
    """A warning when the installed workflow's PR filter does not name the integration branch
    (`configured`, or `dev` when unset, as the installer writes it): a sprint merge then starts
    no sync run (#749). None when it does, or when the workflow is not installed."""
    branches = workflow_branches(path)
    branch = configured or INTEGRATION_BRANCH
    if branches is None or branch in branches:
        return None
    return (f"{path} runs the sync on PRs into {', '.join(branches)}, not the integration branch "
            f"`{branch}` (integration_branch in .agents/config.json), so a sprint merge starts no "
            f"sync run until the schedule catches it up: rerun "
            f"`scripts/install.sh --target <project> --update` from a template checkout to "
            f"rewrite the filter (#749).")


def adopt_orphan_prs(config_path: str = ".agents/config.json") -> bool:
    """`project_sync_adopt_orphan_prs` from the repository's agent configuration: whether an
    orphan PR gets a ticket (#619). False when the file or the key is absent."""
    try:
        with open(config_path, encoding="utf-8") as handle:
            config = json.load(handle)
    except FileNotFoundError:
        return False
    except (OSError, ValueError) as error:
        raise SyncError(f"{config_path} could not be read: {error}") from error
    value = config.get("project_sync_adopt_orphan_prs", False) if isinstance(config, dict) \
        else False
    if not isinstance(value, bool):
        raise SyncError(f"project_sync_adopt_orphan_prs in {config_path} must be true or false, "
                        f"got {json.dumps(value)}.")
    return value


def needs_default_branch(configured: Optional[str], branches: frozenset) -> bool:
    """Whether the default branch stands in for the integration branch: only when the key is
    absent and the repository has no `dev`. A configured branch that does not exist is a typo or
    a branch not yet created, and falling back would run the sync in one-branch mode against the
    maintainer's intent, so it stops the run (#551)."""
    if configured is None:
        return INTEGRATION_BRANCH not in branches
    if configured not in branches:
        raise SyncError(f"integration_branch in .agents/config.json names `{configured}`, "
                        f"which does not exist in this repository: fix the name, or create the "
                        f"branch.")
    return False


def _gh(*args: str) -> str:
    try:
        result = subprocess.run(["gh", *args], check=True, capture_output=True, text=True)
    except (OSError, subprocess.CalledProcessError) as error:
        raise SyncError(f"`gh {' '.join(args)}` failed; log in with `gh auth login`.") from error
    return result.stdout.strip()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--apply", action="store_true",
                        help="write the changes; otherwise print what would change")
    parser.add_argument("--close-merged", action="store_true",
                        help="close sprints whose PR (or prototype branch) merged into the "
                             "integration branch (integration_branch in .agents/config.json, "
                             "default dev), "
                             "their resolved tickets (moving the others to the backlog), and "
                             "released milestones (the workflow; locally the commands are "
                             "printed)")
    parser.add_argument("--project", type=int, metavar="NUMBER",
                        help="the project board number (default: github_project_number in "
                             ".agents/config.json)")
    parser.add_argument("--owner", metavar="LOGIN",
                        help="the user or organization that owns the board (default: "
                             "PROJECT_OWNER, else the repository owner)")
    args = parser.parse_args(argv)

    try:
        repo = os.environ.get("GITHUB_REPOSITORY") or _gh(
            "repo", "view", "--json", "nameWithOwner", "--jq", ".nameWithOwner")
        token = os.environ.get("GITHUB_TOKEN") or _gh("auth", "token")
        in_workflow = "GITHUB_ACTIONS" in os.environ
        project_token = os.environ.get("PROJECT_TOKEN") or (None if in_workflow else token)
        owner = args.owner or os.environ.get("PROJECT_OWNER") or repo.split("/")[0]
        # Closing needs no board, so the project number is read only when the board is.
        number = args.project or (project_number() if project_token else 0)
        configured = integration_branch()
        drift = filter_drift(configured, WORKFLOW_PATH)
        if drift:
            print(f"::warning::{drift}" if in_workflow else f"Warning: {drift}")
        gh = GitHub(repo, token, project_token, owner, number, integration=configured)
        board = gh.board() if project_token else None
        if board is not None and getattr(gh, "board_counts", None):
            listed, readable, matched = gh.board_counts
            print(f"Board: {listed} item(s) listed, {readable} with readable content, "
                  f"{matched} for {repo}.")
            if listed >= CARDINALITY_THRESHOLD:
                cardinality_warning = (
                    f"Board cardinality is high ({listed} items listed, recommended < "
                    f"{CARDINALITY_THRESHOLD}). Archive closed cards older than 14-30 days to "
                    "bound active items and query runtime.")
                print(f"::warning::{cardinality_warning}" if in_workflow else f"Warning: {cardinality_warning}")
        if board is None:
            print("::warning::PROJECT_TOKEN is not set; board statuses are not changed.")
        snap = gh.snapshot()
        for warning in milestone_name_warnings(snap) + milestone_width_warnings(snap):
            print(f"::warning::{warning}" if in_workflow else f"Warning: {warning}")
        # A report only: a candidate stays until fixed by hand.
        found = duplicates(snap)
        if found:
            print("Duplicates:")
            for line in found:
                print(f"::warning::{line}" if in_workflow else f"  {line}")
        pr_field = board is not None and gh.pull_request_field() is not None
        if board is not None and not pr_field:
            print("The board has no `Pull request` text field, so ticket cards do not name "
                  "their PR; `python3 .github/scripts/project_board.py --apply` adds it.")
        actions = plan(snap, board, adopt=adopt_orphan_prs(), pr_field=pr_field)
        execute(actions, gh, args.apply, args.close_merged)
    except SyncError as error:
        print(f"::error::{error}" if "GITHUB_ACTIONS" in os.environ else f"Error: {error}",
              file=sys.stderr)
        return 1
    if not actions:
        print("The board matches the repository.")
    elif not args.apply:
        print(f"{len(actions)} change(s); rerun with --apply to write them.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
