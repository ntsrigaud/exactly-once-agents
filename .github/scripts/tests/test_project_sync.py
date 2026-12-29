"""Tests for the project board reconciler: status rules, the plan, and its execution."""
import http.client
import json
import os
import shlex
import sys
import tempfile
import unittest
import urllib.error
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from io import BytesIO, StringIO
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import project_sync as ps  # noqa: E402

SPRINT = "feat/sprint-4-billing"
TICKET = "feat/ticket-4.1-invoice-model"


def issue(number, state="OPEN", body="", labels=(), subs=()):
    return ps.Issue(number, state, frozenset(labels), body, tuple(subs), f"I_{number}")


def pr(number, state, base, head, body="", draft=False, merged_at=None):
    return ps.PullRequest(number, state, base, head, body, draft, merged_at)


# Merged ticket PRs into the sprint branch that resolve #81 and #82: a sprint merge closes
# only the tickets a merged PR closes (#232).
RESOLVED = (pr(7, "MERGED", SPRINT, TICKET), pr(8, "MERGED", SPRINT, "fix/receipt", "Closes #82"))


def snapshot(prs=(), branches=(), tickets=None, sprint=None, **extra):
    """Sprint #80 on SPRINT with ticket #81 on TICKET (and #82 with no branch line)."""
    tickets = tickets or {
        81: issue(81, body=f"**Ticket branch**: `{TICKET}`"),
        82: issue(82),
    }
    sprint = sprint or issue(80, body=f"**Sprint branch**: `{SPRINT}`", labels=["sprint"],
                             subs=tickets)
    return ps.Snapshot([sprint], tickets, list(prs), frozenset(branches), **extra)


class ReferenceTest(unittest.TestCase):
    def test_reads_every_closing_keyword_form(self):
        body = "Closes #12\nfixes #3, Resolved #40 and refs #9\nclose  #5"
        self.assertEqual(ps.closing_references(body), [3, 5, 12, 40])

    def test_reads_related_references(self):
        body = "Refs #294, Refs #227\nPart of #9\nref: #4\nreferences #5, see #6"
        self.assertEqual(ps.related_references(body), [4, 5, 9, 227, 294])

    def test_ignores_an_empty_body(self):
        self.assertEqual(ps.closing_references(None), [])
        self.assertEqual(ps.related_references(None), [])

    def test_reads_the_branch_line(self):
        self.assertEqual(ps.branch_line(f"Goal\n**Sprint branch**: `{SPRINT}`\n"), SPRINT)
        self.assertIsNone(ps.branch_line("no branch"))


class TicketStatusTest(unittest.TestCase):
    def status(self, *prs, branches=(), number=81):
        snap = snapshot(prs, branches)
        return ps.ticket_status(snap.tickets[number], snap)

    def test_a_planned_ticket_is_ready(self):
        self.assertEqual(self.status(), "Ready")

    def test_a_pushed_branch_is_in_progress(self):
        self.assertEqual(self.status(branches=[TICKET]), "In progress")

    def test_a_draft_pr_is_in_progress(self):
        self.assertEqual(self.status(pr(7, "OPEN", SPRINT, TICKET, draft=True)), "In progress")

    def test_an_open_pr_is_in_review(self):
        self.assertEqual(self.status(pr(7, "OPEN", SPRINT, "fix/other", "Closes #81")),
                         "In review")

    def test_a_merged_closing_pr_integrates_the_ticket(self):
        self.assertEqual(self.status(pr(7, "MERGED", SPRINT, "fix/x", "closes #81")),
                         "Integrated")

    def test_a_merged_pr_from_the_ticket_branch_integrates_it_without_a_keyword(self):
        # A downstream project's PR with no closing keyword, but the head is the ticket's branch.
        self.assertEqual(self.status(pr(7, "MERGED", SPRINT, TICKET)), "Integrated")

    def test_a_merged_refs_pr_leaves_the_ticket_in_progress(self):
        # A downstream project's `Refs #N` PR: one PR of a ticket that takes several.
        self.assertEqual(self.status(pr(7, "MERGED", SPRINT, "fix/a", "Refs #82"), number=82),
                         "In progress")

    def test_an_open_closing_follow_up_puts_an_integrated_ticket_back_in_review(self):
        # A follow-up that closes the ticket again reopens its work (template ADR 0018).
        self.assertEqual(
            self.status(pr(7, "MERGED", SPRINT, "fix/a", "Closes #81"),
                        pr(8, "OPEN", SPRINT, "fix/b", "Closes #81")),
            "In review")
        self.assertEqual(
            self.status(pr(7, "MERGED", SPRINT, "fix/a", "Closes #81"),
                        pr(8, "OPEN", SPRINT, TICKET)),
            "In review")

    def test_an_open_refs_pr_keeps_an_integrated_ticket_integrated(self):
        # #232 was Integrated after #250 merged; changelog PR #255 said `Refs #232` and the next
        # sync moved it back to In review (#263). A `Refs #N` PR only refers to the ticket.
        cases = [
            pr(8, "OPEN", SPRINT, "docs/sprint-4-changelog", "Refs #81"),
            pr(8, "OPEN", SPRINT, TICKET, "Refs #81"),
            pr(8, "OPEN", SPRINT, "fix/b", "Refs #81", draft=True),
        ]
        for follow_up in cases:
            with self.subTest(follow_up=follow_up):
                self.assertEqual(
                    self.status(pr(7, "MERGED", SPRINT, TICKET), follow_up), "Integrated")

    def test_an_open_refs_pr_alone_is_in_review(self):
        self.assertEqual(self.status(pr(8, "OPEN", SPRINT, "fix/b", "Refs #82"), number=82),
                         "In review")
        self.assertEqual(
            self.status(pr(7, "MERGED", SPRINT, "fix/a", "Refs #82"),
                        pr(8, "OPEN", SPRINT, "fix/b", "Refs #82"), number=82),
            "In review")
        self.assertEqual(
            self.status(pr(8, "OPEN", SPRINT, "fix/b", "Refs #82", draft=True), number=82),
            "In progress")

    def test_the_sync_leaves_an_integrated_ticket_alone_while_a_refs_pr_is_open(self):
        snap = snapshot([pr(250, "MERGED", SPRINT, TICKET),
                         pr(255, "OPEN", SPRINT, "docs/sprint-4-changelog", "Refs #81")],
                        branches=[SPRINT])
        board = {("Issue", 80): ps.BoardItem("PVTI_n80", "In progress"),
                 ("Issue", 81): ps.BoardItem("PVTI_n81", "Integrated"),
                 ("Issue", 82): ps.BoardItem("PVTI_n82", "Ready")}
        self.assertEqual(ps.plan(snap, board), [])

    def test_an_abandoned_pr_is_ignored(self):
        self.assertEqual(self.status(pr(7, "CLOSED", SPRINT, "fix/x", "Closes #81")), "Ready")

    def test_a_new_draft_after_an_abandoned_branch_pr_is_in_progress(self):
        self.assertEqual(self.status(pr(7, "CLOSED", SPRINT, TICKET),
                                     pr(8, "OPEN", SPRINT, TICKET, draft=True)),
                         "In progress")

    def test_a_merged_refs_pr_from_the_ticket_branch_is_partial(self):
        # A ticket that takes several PRs may reuse its branch; `Refs #N` marks the partial ones.
        self.assertEqual(self.status(pr(7, "MERGED", SPRINT, TICKET, "Refs #81")),
                         "In progress")

    def test_a_ticket_branch_pr_referring_to_another_issue_still_integrates(self):
        self.assertEqual(self.status(pr(7, "MERGED", SPRINT, TICKET, "Refs #82")),
                         "Integrated")

    def test_the_sprint_pr_does_not_move_its_tickets(self):
        # Sprint PRs list their tickets with closing keywords; they stay Integrated meanwhile.
        self.assertEqual(
            self.status(pr(7, "MERGED", SPRINT, TICKET),
                        pr(9, "OPEN", "dev", SPRINT, "Closes #81, closes #82")),
            "Integrated")

    def test_closed_is_done_and_proposed_is_backlog(self):
        snap = snapshot()
        self.assertEqual(ps.ticket_status(issue(81, "CLOSED"), snap), "Done")
        self.assertEqual(ps.ticket_status(issue(81, labels=["proposed"]), snap), "Backlog")


class SprintStatusTest(unittest.TestCase):
    def status(self, *prs, branches=(), sprint=None):
        snap = snapshot(prs, branches, sprint=sprint)
        return ps.sprint_status(snap.sprints[0], snap)

    def test_a_sprint_with_tickets_is_ready_and_without_is_backlog(self):
        self.assertEqual(self.status(), "Ready")
        self.assertEqual(self.status(sprint=issue(80, labels=["sprint"])), "Backlog")

    def test_a_pushed_sprint_branch_is_in_progress(self):
        self.assertEqual(self.status(branches=[SPRINT]), "In progress")

    def test_an_open_sprint_pr_into_dev_is_in_review(self):
        self.assertEqual(self.status(pr(9, "OPEN", "dev", SPRINT), branches=[SPRINT]),
                         "In review")

    def test_a_pr_into_another_base_is_not_the_sprint_pr(self):
        self.assertEqual(self.status(pr(9, "OPEN", "main", SPRINT), branches=[SPRINT]),
                         "In progress")

    def test_an_inserted_sprint_is_recognised(self):
        lettered = "feat/sprint-2b-ci-runner"
        sprint = issue(80, body=f"**Sprint branch**: `{lettered}`", labels=["sprint"], subs=[81])
        self.assertEqual(self.status(pr(9, "OPEN", "dev", lettered), sprint=sprint), "In review")


class TicketBranchTest(unittest.TestCase):
    def test_a_split_ticket_takes_one_letter_after_the_ticket_number(self):
        # A ticket split by the size cap continues its number: 36.1, then 36.1b (#487).
        for name in ("feat/ticket-36.1b-x", "feat/ticket-36.1-x", "ci/ticket-2b.3c-x"):
            with self.subTest(name=name):
                self.assertTrue(ps.TICKET_BRANCH.match(name))
        for name in ("feat/ticket-36.1bc-x", "feat/ticket-36.1B-x", "feat/split-36.1b-x",
                     "feat/sprint-36-replay"):
            with self.subTest(name=name):
                self.assertIsNone(ps.TICKET_BRANCH.match(name))


class PlanTest(unittest.TestCase):
    def board(self, **statuses):
        return {("Issue", int(n[1:])): ps.BoardItem(f"PVTI_{n}", s) for n, s in statuses.items()}

    def test_only_differences_are_planned(self):
        snap = snapshot([pr(7, "MERGED", SPRINT, TICKET)], [SPRINT])
        actions = ps.plan(snap, self.board(n80="In progress", n81="In progress", n82="Ready"))
        self.assertEqual(actions, [ps.SetStatus(81, "Integrated", "In progress", "PVTI_n81",
                                                "I_81")])

    def test_a_matching_board_plans_nothing(self):
        snap = snapshot([pr(7, "MERGED", SPRINT, TICKET)], [SPRINT])
        board = self.board(n80="In progress", n81="Integrated", n82="Ready")
        self.assertEqual(ps.plan(snap, board), [])

    def test_open_items_missing_from_the_board_are_added(self):
        actions = ps.plan(snapshot(), self.board(n80="Ready", n81="Ready"))
        self.assertEqual(actions, [ps.SetStatus(82, "Ready", None, None, "I_82")])

    def test_closed_items_missing_from_the_board_are_not_added(self):
        tickets = {81: issue(81, "CLOSED")}
        sprint = issue(80, "CLOSED", labels=["sprint"], subs=[81])
        self.assertEqual(ps.plan(snapshot(tickets=tickets, sprint=sprint), {}), [])

    def test_a_merged_sprint_pr_closes_the_sprint_and_its_open_tickets(self):
        tickets = {81: issue(81), 82: issue(82, "CLOSED")}
        snap = snapshot([pr(7, "MERGED", SPRINT, "fix/invoice", "Closes #81"),
                         pr(90, "MERGED", "dev", SPRINT)], tickets=tickets,
                        sprint=issue(80, body=f"**Sprint branch**: `{SPRINT}`",
                                     labels=["sprint"], subs=[81, 82]))
        self.assertEqual(ps.plan(snap, None), [ps.CloseSprint(80, 90, (81,))])

    def test_an_abandoned_sprint_pr_does_not_hide_the_merged_one(self):
        snap = snapshot([*RESOLVED, pr(89, "CLOSED", "dev", SPRINT),
                         pr(90, "MERGED", "dev", SPRINT)])
        self.assertEqual(ps.plan(snap, None), [ps.CloseSprint(80, 90, (81, 82))])

    def test_without_the_board_only_closing_is_planned(self):
        self.assertEqual(ps.plan(snapshot([pr(7, "MERGED", SPRINT, TICKET)]), None), [])

    def test_pull_requests_on_the_board_follow_their_state(self):
        board = {("PullRequest", 7): ps.BoardItem("PVTI_7", "In review"),
                 **self.board(n80="Ready", n81="Integrated", n82="Ready")}
        actions = ps.plan(snapshot([pr(7, "MERGED", SPRINT, TICKET)]), board)
        self.assertEqual(actions, [ps.SetStatus(7, "Done", "In review", "PVTI_7")])

    def test_a_pr_naming_no_issue_is_left_unlinked(self):
        # #402 (template ADR 0031): a bot PR exempt from the issue reference names no issue; it
        # moves no ticket or sprint, is not added to the board, and raises nothing.
        bump = "dependabot/pip/requests-2.32.0"
        snap = snapshot([pr(30, "OPEN", "dev", bump, "Bumps requests from 2.31.0 to 2.32.0."),
                         pr(31, "MERGED", "dev", bump + "-1", "", merged_at="2026-10-26T00:00:00Z"),
                         pr(32, "OPEN", SPRINT, bump + "-2", None)])
        board = self.board(n80="Ready", n81="Ready", n82="Ready")
        self.assertEqual(ps.plan(snap, board), [])
        self.assertEqual(ps.plan(snap, None), [])
        self.assertEqual(ps.ticket_status(snap.tickets[81], snap), "Ready")

    def test_other_items_keep_their_manual_status(self):
        board = {("Issue", 5): ps.BoardItem("PVTI_5", "In progress"),
                 **self.board(n80="Ready", n81="Ready", n82="Ready")}
        self.assertEqual(ps.plan(snapshot(), board), [])

    def test_a_published_release_closes_only_its_own_milestone(self):
        snap = snapshot(open_milestones=[{"number": 2, "title": "M1 Billing (v0.3.0)"},
                                         {"number": 3, "title": "M2 Reports (v0.4.0)"}],
                        releases=frozenset({"v0.3.0"}))
        self.assertEqual(ps.plan(snap, None),
                         [ps.CloseMilestone(2, "M1 Billing (v0.3.0)", (), "v0.3.0")])


class SprintCloseResolvedTest(unittest.TestCase):
    """A sprint merge closes only the tickets a merged PR closes (#232); each other open ticket
    leaves the sprint for the backlog (#262)."""

    UNWORKED = ps.MoveToBacklog(82, 80, "no merged PR closes it", "I_82", "I_80")

    def plan(self, *prs, board=None):
        return ps.plan(snapshot([pr(90, "MERGED", "dev", SPRINT), *prs]), board)

    def test_only_the_resolved_ticket_closes_and_the_unworked_one_moves_to_the_backlog(self):
        # The move comes first: the sprint closes last, so a failed run is retried in full.
        self.assertEqual(self.plan(pr(7, "MERGED", SPRINT, TICKET)),
                         [self.UNWORKED, ps.CloseSprint(80, 90, (81,))])

    def test_a_merged_pr_into_dev_that_closes_the_ticket_resolves_it(self):
        actions = self.plan(pr(7, "MERGED", SPRINT, TICKET),
                            pr(8, "MERGED", "dev", "fix/late", "Closes #82"))
        self.assertEqual(actions, [ps.CloseSprint(80, 90, (81, 82))])

    def test_unmerged_and_partial_prs_resolve_nothing(self):
        actions = self.plan(pr(7, "OPEN", SPRINT, TICKET),
                            pr(8, "CLOSED", SPRINT, "fix/x", "Closes #82"),
                            pr(9, "MERGED", SPRINT, "fix/y", "Refs #82"))
        self.assertEqual(actions, [
            ps.MoveToBacklog(81, 80, "no merged PR closes it", "I_81", "I_80"),
            self.UNWORKED, ps.CloseSprint(80, 90, ())])

    def test_a_ticket_with_only_a_merged_refs_pr_moves_to_the_backlog(self):
        actions = self.plan(pr(7, "MERGED", SPRINT, TICKET),
                            pr(9, "MERGED", SPRINT, "fix/y", "Refs #82"))
        self.assertEqual(actions, [self.UNWORKED, ps.CloseSprint(80, 90, (81,))])

    def test_a_pr_into_another_branch_resolves_nothing(self):
        actions = self.plan(pr(7, "MERGED", "feat/sprint-5-other", TICKET))
        self.assertIn(ps.MoveToBacklog(81, 80, "no merged PR closes it", "I_81", "I_80"),
                      actions)

    def test_the_sprint_pr_naming_a_ticket_does_not_resolve_it(self):
        snap = snapshot([pr(90, "MERGED", "dev", SPRINT, "Closes #81, closes #82")])
        self.assertEqual(ps.plan(snap, None)[:2], [
            ps.MoveToBacklog(81, 80, "no merged PR closes it", "I_81", "I_80"), self.UNWORKED])

    def test_a_moved_ticket_carries_its_board_item_and_gets_no_other_status(self):
        board = {("Issue", n): ps.BoardItem(f"PVTI_n{n}", "In progress") for n in (80, 81, 82)}
        actions = self.plan(pr(7, "MERGED", SPRINT, TICKET), board=board)
        self.assertEqual(actions, [
            ps.MoveToBacklog(82, 80, "no merged PR closes it", "I_82", "I_80", "PVTI_n82",
                             "In progress", True),
            ps.CloseSprint(80, 90, (81,))])

    def test_a_moved_ticket_missing_from_the_board_is_added(self):
        board = {("Issue", n): ps.BoardItem(f"PVTI_n{n}", "Ready") for n in (80, 81)}
        actions = self.plan(pr(7, "MERGED", SPRINT, TICKET), board=board)
        self.assertEqual(actions[0], ps.MoveToBacklog(82, 80, "no merged PR closes it", "I_82",
                                                      "I_80", None, None, True))

    def run_execute(self, action, apply, close_merged):
        gh = FakeGitHub()
        with redirect_stdout(StringIO()):
            lines = ps.execute([action, ps.CloseSprint(80, 90, (81,))], gh, apply, close_merged)
        return gh.writes, lines

    def test_close_merged_unlinks_the_ticket_and_sets_backlog_before_closing_the_sprint(self):
        moved = ps.MoveToBacklog(82, 80, "no merged PR closes it", "I_82", "I_80", "PVTI_n82",
                                 "Ready", True)
        writes, lines = self.run_execute(moved, apply=True, close_merged=True)
        self.assertEqual(writes[:2], [("unlink", "I_80", "I_82"),
                                      ("status", "PVTI_n82", "Backlog")])
        self.assertEqual([w[1] for w in writes if w[0] == "close"], [81, 80])
        self.assertNotIn(82, [w[1] for w in writes])
        self.assertIn("#82 moved to the backlog: no merged PR closes it", lines)
        self.assertIn("#82: Ready -> Backlog", lines)

    def test_a_ticket_missing_from_the_board_is_added_then_set_to_backlog(self):
        moved = ps.MoveToBacklog(82, 80, "no merged PR closes it", "I_82", "I_80", None, None,
                                 True)
        writes, lines = self.run_execute(moved, apply=True, close_merged=True)
        self.assertEqual(writes[:3], [("unlink", "I_80", "I_82"), ("add", "I_82"),
                                      ("status", "PVTI_I_82", "Backlog")])
        self.assertIn("#82: added to the board -> Backlog", lines)

    def test_a_ticket_already_in_backlog_only_leaves_the_sprint(self):
        moved = ps.MoveToBacklog(82, 80, "no merged PR closes it", "I_82", "I_80", "PVTI_n82",
                                 "Backlog", True)
        writes, _ = self.run_execute(moved, apply=True, close_merged=True)
        self.assertEqual([w for w in writes if w[0] != "close"], [("unlink", "I_80", "I_82")])

    def test_without_the_board_the_ticket_only_leaves_the_sprint(self):
        writes, lines = self.run_execute(self.UNWORKED, apply=True, close_merged=True)
        self.assertEqual([w for w in writes if w[0] != "close"], [("unlink", "I_80", "I_82")])
        self.assertIn("#82 moved to the backlog: no merged PR closes it", lines)

    def test_without_close_merged_the_move_is_printed_and_nothing_written(self):
        moved = ps.MoveToBacklog(82, 80, "no merged PR closes it", "I_82", "I_80", "PVTI_n82",
                                 "Ready", True)
        for apply in (True, False):
            writes, lines = self.run_execute(moved, apply=apply, close_merged=False)
            with self.subTest(apply=apply):
                self.assertEqual(writes, [])
                self.assertIn("#82 moved to the backlog: no merged PR closes it", lines)
                self.assertIn("#82: Ready -> Backlog", lines)
                unlink = [shlex.split(line) for line in lines if "removeSubIssue" in line]
                self.assertEqual(len(unlink), 1)
                self.assertEqual(unlink[0][:5], ["gh", "api", "graphql", "-f", unlink[0][4]])
                self.assertIn('issueId: "I_80"', unlink[0][4])
                self.assertIn('subIssueId: "I_82"', unlink[0][4])
                command = next(line.strip() for line in lines if "removeSubIssue" in line)
                self.assertEqual(command, shlex.join(shlex.split(command)))

    def test_the_next_run_keeps_a_moved_ticket_in_the_backlog(self):
        # Unlinked, the ticket is an issue in its milestone outside any sprint: with no open PR
        # for it, it stays Backlog, even with a merged `Refs #N` PR or its branch pushed.
        sprint = issue(80, "CLOSED", body=f"**Sprint branch**: `{SPRINT}`", labels=["sprint"],
                       subs=[81])
        tickets = {81: issue(81, "CLOSED")}
        moved = issue(82, body="**Ticket branch**: `feat/ticket-4.2-receipts`")
        snap = snapshot([pr(90, "MERGED", "dev", SPRINT),
                         pr(9, "MERGED", SPRINT, "fix/y", "Refs #82")],
                        ["feat/ticket-4.2-receipts"], tickets=tickets, sprint=sprint,
                        milestone_issues={82: moved},
                        open_milestones=[{"number": 4, "title": PATCH, "issues": [82]}])
        board = {("Issue", 80): ps.BoardItem("PVTI_n80", "Done"),
                 ("Issue", 81): ps.BoardItem("PVTI_n81", "Done"),
                 ("Issue", 82): ps.BoardItem("PVTI_n82", "Backlog")}
        self.assertEqual(ps.plan(snap, board), [])


PATCH = "Patch (v3.6.1)"


def milestone_snapshot(prs=(), issues=None, releases=(), number=4, **extra):
    """Sprint #80 (tickets #81, #82) plus open milestone #4 holding `issues` (standalone work)."""
    issues = issues if issues is not None else {5: issue(5)}
    return snapshot(prs, milestone_issues=issues, releases=frozenset(releases),
                    open_milestones=[{"number": number, "title": PATCH, "issues": sorted(issues)}],
                    **extra)


class MilestoneIssueTest(unittest.TestCase):
    """Issues in an open milestone outside any sprint, such as a patch release's fixes (#109)."""

    SPRINT_BOARD = {("Issue", n): ps.BoardItem(f"PVTI_n{n}", "Ready") for n in (80, 81, 82)}

    def plan(self, snap, **statuses):
        board = dict(self.SPRINT_BOARD)
        board.update({("Issue", int(n[1:])): ps.BoardItem(f"PVTI_{n}", s)
                      for n, s in statuses.items()})
        return ps.plan(snap, board)

    def test_a_standalone_issue_follows_its_closing_pr(self):
        cases = [
            ((pr(7, "OPEN", "dev", "fix/x", "Closes #5", draft=True),), "In progress"),
            ((pr(7, "OPEN", "dev", "fix/x", "Closes #5"),), "In review"),
            ((pr(7, "MERGED", "dev", "fix/x", "Closes #5"),), "Integrated"),
        ]
        for prs, status in cases:
            with self.subTest(status=status):
                self.assertEqual(self.plan(milestone_snapshot(prs), n5="Backlog"),
                                 [ps.SetStatus(5, status, "Backlog", "PVTI_n5", "I_5")])

    def test_a_standalone_issue_without_an_open_or_closing_pr_is_backlog(self):
        # Outside a sprint, only a PR for it takes an issue off the backlog (#262).
        cases = [(), (pr(7, "MERGED", "dev", "fix/x", "Refs #5"),),
                 (pr(7, "CLOSED", "dev", "fix/x", "Closes #5"),)]
        for prs in cases:
            with self.subTest(prs=prs):
                self.assertEqual(self.plan(milestone_snapshot(prs), n5="Ready"),
                                 [ps.SetStatus(5, "Backlog", "Ready", "PVTI_n5", "I_5")])
        snap = milestone_snapshot(issues={5: issue(5, body="**Ticket branch**: `fix/x`")},
                                  branches=["fix/x"])
        self.assertEqual(self.plan(snap, n5="Backlog"), [])

    def test_an_open_refs_pr_keeps_an_integrated_standalone_issue_integrated(self):
        # Outside a sprint too, a `Refs #N` PR does not reopen a merged issue (#263); alone, an
        # open `Refs #N` PR takes it off the backlog as before (template ADR 0017).
        merged = pr(7, "MERGED", "dev", "fix/x", "Closes #5")
        refs = pr(8, "OPEN", "dev", "docs/notes", "Refs #5")
        self.assertEqual(self.plan(milestone_snapshot([merged, refs]), n5="Integrated"), [])
        self.assertEqual(self.plan(milestone_snapshot([refs]), n5="Backlog"),
                         [ps.SetStatus(5, "In review", "Backlog", "PVTI_n5", "I_5")])

    def test_a_missing_standalone_issue_is_added(self):
        snap = milestone_snapshot([pr(7, "OPEN", "dev", "fix/x", "Closes #5")])
        self.assertEqual(self.plan(snap), [ps.SetStatus(5, "In review", None, None, "I_5")])

    def test_closed_is_done_and_proposed_is_backlog(self):
        snap = milestone_snapshot(issues={5: issue(5, "CLOSED"), 6: issue(6, labels=["proposed"])})
        self.assertEqual(self.plan(snap, n5="In review", n6="Ready"),
                         [ps.SetStatus(5, "Done", "In review", "PVTI_n5", "I_5"),
                          ps.SetStatus(6, "Backlog", "Ready", "PVTI_n6", "I_6")])
        self.assertEqual(self.plan(milestone_snapshot(issues={5: issue(5, "CLOSED")})), [])

    def test_sprints_and_their_tickets_keep_the_sprint_rules(self):
        # The sprint and its tickets are often in the milestone too; they are planned once.
        snap = milestone_snapshot([pr(7, "MERGED", SPRINT, TICKET)],
                                  issues={80: issue(80, labels=["sprint"]), 81: issue(81)})
        self.assertEqual(self.plan(snap),
                         [ps.SetStatus(81, "Integrated", "Ready", "PVTI_n81", "I_81")])

    def test_a_release_closes_its_milestone_and_integrated_issues(self):
        snap = milestone_snapshot([pr(7, "MERGED", "dev", "fix/x", "Closes #5")],
                                  issues={5: issue(5), 6: issue(6, "CLOSED")},
                                  releases=["v3.6.1"])
        self.assertEqual(ps.plan(snap, None), [ps.CloseMilestone(4, PATCH, (5,), "v3.6.1")])

    def test_unfinished_work_keeps_a_released_milestone_open(self):
        snap = milestone_snapshot([pr(7, "MERGED", "dev", "fix/x", "Closes #5")],
                                  issues={5: issue(5), 6: issue(6)}, releases=["v3.6.1"])
        actions = ps.plan(snap, None)
        self.assertEqual(len(actions), 1)
        self.assertIsInstance(actions[0], ps.KeepMilestoneOpen)
        self.assertEqual((actions[0].number, actions[0].title), (4, PATCH))
        self.assertIn("#6 (Backlog)", actions[0].reason)
        self.assertNotIn("#5", actions[0].reason)

    def test_tickets_closed_by_their_sprint_in_the_same_run_do_not_block(self):
        tickets = {81: issue(81)}
        sprint = issue(80, body=f"**Sprint branch**: `{SPRINT}`", labels=["sprint"], subs=[81])
        snap = milestone_snapshot([pr(7, "MERGED", SPRINT, "fix/invoice", "Closes #81"),
                                   pr(90, "MERGED", "dev", SPRINT)], tickets=tickets,
                                  sprint=sprint, issues={80: sprint, 81: tickets[81]},
                                  releases=["v3.6.1"])
        self.assertEqual(ps.plan(snap, None), [ps.CloseSprint(80, 90, (81,)),
                                               ps.CloseMilestone(4, PATCH, (), "v3.6.1")])


def patch_snapshot(prs=(), releases=(), tickets=None, title="v3.6.1: Patch"):
    """Patch sprint #80 without a sprint branch, tickets #81 and #82, all in milestone #4."""
    tickets = tickets or {81: issue(81), 82: issue(82)}
    sprint = issue(80, labels=["sprint"], subs=tickets)
    return snapshot(prs, tickets=tickets, sprint=sprint, releases=frozenset(releases),
                    milestone_issues={80: sprint, **tickets},
                    open_milestones=[{"number": 4, "title": title, "issues": [80, *tickets]}])


class PatchSprintTest(unittest.TestCase):
    """A patch release's sprint: no sprint branch, its tickets' PRs go into `dev` (#115)."""

    def status(self, *prs):
        snap = patch_snapshot(prs)
        return ps.sprint_status(snap.sprints[0], snap)

    def test_its_status_follows_its_tickets(self):
        cases = [
            ((), "Ready"),
            ((pr(7, "OPEN", "dev", "fix/a", "Closes #81", draft=True),), "In progress"),
            ((pr(7, "OPEN", "dev", "fix/a", "Closes #81"),), "In progress"),
            ((pr(7, "MERGED", "dev", "fix/a", "Closes #81"),), "In progress"),
            ((pr(7, "MERGED", "dev", "fix/a", "Closes #81"),
              pr(8, "MERGED", "dev", "fix/b", "Closes #82")), "Integrated"),
        ]
        for prs, status in cases:
            with self.subTest(status=status, prs=len(prs)):
                self.assertEqual(self.status(*prs), status)

    def test_a_closed_ticket_counts_as_finished(self):
        snap = patch_snapshot([pr(7, "MERGED", "dev", "fix/a", "Closes #81")],
                              tickets={81: issue(81), 82: issue(82, "CLOSED")})
        self.assertEqual(ps.sprint_status(snap.sprints[0], snap), "Integrated")

    def test_a_release_closes_its_tickets_then_the_sprint(self):
        prs = [pr(7, "MERGED", "dev", "fix/a", "Closes #81"),
               pr(8, "MERGED", "dev", "fix/b", "Closes #82")]
        self.assertEqual(ps.plan(patch_snapshot(prs, ["v3.6.1"]), None),
                         [ps.CloseMilestone(4, "v3.6.1: Patch", (81, 82, 80), "v3.6.1")])

    def test_an_unfinished_ticket_keeps_the_sprint_and_milestone_open(self):
        snap = patch_snapshot([pr(7, "MERGED", "dev", "fix/a", "Closes #81")], ["v3.6.1"])
        actions = ps.plan(snap, None)
        self.assertEqual(len(actions), 1)
        self.assertIsInstance(actions[0], ps.KeepMilestoneOpen)
        self.assertIn("#82 (Ready)", actions[0].reason)
        self.assertIn("#80 (In progress)", actions[0].reason)
        self.assertNotIn("#81", actions[0].reason)

    def test_its_tickets_close_with_it_when_outside_the_milestone(self):
        prs = [pr(7, "MERGED", "dev", "fix/a", "Closes #81"),
               pr(8, "MERGED", "dev", "fix/b", "Closes #82")]
        snap = patch_snapshot(prs, ["v3.6.1"])
        snap.open_milestones[0]["issues"] = [80]
        self.assertEqual(ps.plan(snap, None),
                         [ps.CloseMilestone(4, "v3.6.1: Patch", (81, 82, 80), "v3.6.1")])

    def test_a_sprint_with_a_branch_is_not_closed_by_the_release(self):
        snap = milestone_snapshot(issues={80: snapshot().sprints[0]}, releases=["v3.6.1"])
        actions = ps.plan(snap, None)
        self.assertIsInstance(actions[0], ps.KeepMilestoneOpen)
        self.assertIn("#80 (Ready)", actions[0].reason)


HOTFIX = "hotfix/3.6.2-notes-link"
HOTFIX_TITLE = "M07 — Hotfix notes link (v3.6.2)"
HOTFIX_PR = pr(100, "MERGED", "main", HOTFIX, "Closes #71", merged_at="2026-10-04T09:00:00Z")
BACK_MERGE = pr(101, "MERGED", "dev", "main", "Closes #72", merged_at="2026-10-05T09:00:00Z")
CONFLICT_BACK_MERGE = pr(101, "MERGED", "dev", "chore/hotfix-3.6.2-into-dev", "Closes #72")
BACK_MERGE_LINE = "**Ticket branch**: `chore/hotfix-3.6.2-into-dev`"


def hotfix_snapshot(prs=(), releases=("v3.6.2",), tickets=None, **extra):
    """Hotfix milestone #7 (template ADR 0043): patch sprint #70 holds the hotfix ticket #71 on
    HOTFIX and the back-merge issue #72. Sprint #80 on SPRINT (tickets #81, #82) is open."""
    if tickets is None:
        tickets = {71: issue(71, body=f"**Ticket branch**: `{HOTFIX}`", labels=["fix", "hotfix"]),
                   72: issue(72, body=BACK_MERGE_LINE)}
    patch = issue(70, labels=["sprint"], subs=tickets)
    sprint_tickets = {81: issue(81, body=f"**Ticket branch**: `{TICKET}`"), 82: issue(82)}
    sprint = issue(80, body=f"**Sprint branch**: `{SPRINT}`", labels=["sprint"],
                   subs=sprint_tickets)
    return ps.Snapshot([sprint, patch], {**sprint_tickets, **tickets}, list(prs), frozenset(),
                       [{"number": 7, "title": HOTFIX_TITLE, "issues": [70, *tickets]}],
                       frozenset(releases), {70: patch, **tickets}, "main", **extra)


class HotfixReleaseTest(unittest.TestCase):
    """A hotfix (template ADR 0043): its PR into the default branch is the patch's release PR,
    and its milestone closes once the tag is on the default branch and the back-merge issue is
    Integrated (#443)."""

    def status(self, snap, number):
        return ps.ticket_status(snap.tickets[number], snap)

    def test_the_hotfix_ticket_is_integrated_when_its_pr_into_the_default_branch_merges(self):
        open_pr = pr(100, "OPEN", "main", HOTFIX, "Closes #71")
        self.assertEqual(self.status(hotfix_snapshot([open_pr]), 71), "In review")
        self.assertEqual(self.status(hotfix_snapshot([HOTFIX_PR]), 71), "Integrated")

    def test_the_back_merge_issue_is_integrated_when_its_pr_into_dev_merges(self):
        self.assertEqual(self.status(hotfix_snapshot([HOTFIX_PR]), 72), "Ready")
        for back_merge in (BACK_MERGE, CONFLICT_BACK_MERGE):
            with self.subTest(head=back_merge.head):
                self.assertEqual(self.status(hotfix_snapshot([HOTFIX_PR, back_merge]), 72),
                                 "Integrated")

    def test_the_tag_and_the_back_merge_close_the_milestone_and_its_patch_sprint(self):
        closed = {71: issue(71, "CLOSED", f"**Ticket branch**: `{HOTFIX}`"),
                  72: issue(72, body=BACK_MERGE_LINE)}
        cases = [(None, (71, 72, 70)), (closed, (72, 70))]  # GitHub closes #71 on its merge
        for tickets, issues in cases:
            with self.subTest(issues=issues):
                snap = hotfix_snapshot([HOTFIX_PR, BACK_MERGE], tickets=tickets)
                self.assertEqual(ps.plan(snap, None),
                                 [ps.CloseMilestone(7, HOTFIX_TITLE, issues, "v3.6.2")])

    def test_a_released_hotfix_without_its_merged_back_merge_stays_open_and_warns(self):
        open_back_merge = pr(101, "OPEN", "dev", "main", "Closes #72")
        for prs, status in (([HOTFIX_PR], "Ready"), ([HOTFIX_PR, open_back_merge], "In review")):
            with self.subTest(status=status):
                actions = ps.plan(hotfix_snapshot(prs), None)
                self.assertEqual(actions[0], ps.BackMergePending(7, HOTFIX_TITLE, "v3.6.2",
                                                                 f"#72 ({status})"))
                self.assertIsInstance(actions[1], ps.KeepMilestoneOpen)
                self.assertIn(f"#72 ({status})", actions[1].reason)
                self.assertEqual(len(actions), 2)

    def back_merges(self, tickets, version="v3.6.2"):
        snap = hotfix_snapshot(tickets=tickets)
        return ps.back_merge_issues(snap.open_milestones[0], version, snap)

    def test_a_back_merge_issue_is_recognised_by_its_branch_line_not_by_elimination(self):
        hotfix = issue(71, body=f"**Ticket branch**: `{HOTFIX}`", labels=["hotfix"])
        no_line = issue(72, body="Back-merge of v3.6.2 from `main` into `dev`.")
        self.assertEqual(self.back_merges({71: hotfix, 72: issue(72, body=BACK_MERGE_LINE)}), [72])
        self.assertEqual(self.back_merges({71: hotfix, 72: no_line}), [])

    def test_an_unrelated_issue_in_a_hotfix_milestone_is_not_a_back_merge_issue(self):
        # It is ignored here, not named in a back-merge warning of its own: its open status
        # already keeps the milestone open, and the unfinished list names it (#488).
        hotfix = issue(71, body=f"**Ticket branch**: `{HOTFIX}`", labels=["hotfix"])
        back_merge = issue(72, body=BACK_MERGE_LINE)
        other = issue(73, body="**Ticket branch**: `fix/ticket-9.1-extra`")
        other_version = issue(74, body="**Ticket branch**: `chore/hotfix-3.6.3-into-dev`")
        tickets = {71: hotfix, 72: back_merge, 73: other, 74: other_version}
        self.assertEqual(self.back_merges(tickets), [72])
        snap = hotfix_snapshot([HOTFIX_PR, BACK_MERGE], tickets=tickets)
        actions = ps.plan(snap, None)
        self.assertFalse([a for a in actions if isinstance(a, ps.BackMergePending)])
        self.assertEqual(len(actions), 1)
        self.assertIsInstance(actions[0], ps.KeepMilestoneOpen)
        self.assertIn("#73", actions[0].reason)

    def test_two_hotfix_tickets_of_the_version_share_one_back_merge_issue(self):
        second = issue(73, body="**Ticket branch**: `hotfix/3.6.2-second-fix`", labels=["hotfix"])
        tickets = {71: issue(71, body=f"**Ticket branch**: `{HOTFIX}`", labels=["hotfix"]),
                   73: second, 72: issue(72, body=BACK_MERGE_LINE)}
        self.assertEqual(self.back_merges(tickets), [72])
        second_pr = pr(102, "MERGED", "main", "hotfix/3.6.2-second-fix", "Closes #73",
                       merged_at="2026-10-04T10:00:00Z")
        snap = hotfix_snapshot([HOTFIX_PR, second_pr, BACK_MERGE], tickets=tickets)
        actions = ps.plan(snap, None)
        self.assertEqual(len(actions), 1)
        self.assertIsInstance(actions[0], ps.CloseMilestone)

    def test_a_hotfix_ticket_of_another_version_makes_the_milestone_a_normal_one(self):
        tickets = {71: issue(71, body="**Ticket branch**: `hotfix/3.6.3-other`", labels=["hotfix"]),
                   72: issue(72, body=BACK_MERGE_LINE)}
        self.assertIsNone(self.back_merges(tickets))
        snap = hotfix_snapshot([HOTFIX_PR, BACK_MERGE], tickets=tickets)
        self.assertFalse([a for a in ps.plan(snap, None) if isinstance(a, ps.BackMergePending)])

    def test_the_warning_is_printed_and_writes_nothing(self):
        actions = [ps.BackMergePending(7, HOTFIX_TITLE, "v3.6.2", "#72 (Ready)")]
        expected = (f"Milestone {HOTFIX_TITLE!r}: hotfix v3.6.2 released but its back-merge "
                    "into `dev` has not merged: #72 (Ready)")
        for env, prefix in (({}, "Warning: "), ({"GITHUB_ACTIONS": "true"}, "::warning::")):
            with self.subTest(prefix=prefix), mock.patch.dict(os.environ, env, clear=True):
                gh = FakeGitHub()
                with redirect_stdout(StringIO()):
                    lines = ps.execute(actions, gh, True, True)
                self.assertEqual(gh.writes, [])
                self.assertEqual(lines, [prefix + expected])

    def test_a_hotfix_milestone_without_a_back_merge_issue_stays_open(self):
        tickets = {71: issue(71, "CLOSED", f"**Ticket branch**: `{HOTFIX}`")}
        actions = ps.plan(hotfix_snapshot([HOTFIX_PR], tickets=tickets), None)
        self.assertEqual(actions[0], ps.BackMergePending(7, HOTFIX_TITLE, "v3.6.2", ""))
        self.assertEqual(actions[1], ps.KeepMilestoneOpen(
            7, HOTFIX_TITLE, "it holds no back-merge issue (template ADR 0043)"))
        gh = FakeGitHub()
        with redirect_stdout(StringIO()), mock.patch.dict(os.environ, {}, clear=True):
            lines = ps.execute(actions[:1], gh, False, False)
        self.assertEqual(lines, [f"Warning: Milestone {HOTFIX_TITLE!r}: hotfix v3.6.2 released "
                                 "but it holds no back-merge issue"])

    def test_a_tag_not_on_the_default_branch_closes_nothing(self):
        snap = hotfix_snapshot([HOTFIX_PR, BACK_MERGE], releases=(),
                               unreachable=frozenset({"v3.6.2"}))
        self.assertEqual(ps.plan(snap, None),
                         [ps.ReleaseNotOnDefaultBranch(7, HOTFIX_TITLE, "v3.6.2", "main")])
        self.assertEqual(ps.plan(hotfix_snapshot([HOTFIX_PR], releases=()), None), [])

    def test_the_back_merge_pr_moves_no_other_issue(self):
        board = {("Issue", n): ps.BoardItem(f"PVTI_n{n}", "Ready")
                 for n in (70, 71, 72, 80, 81, 82)}
        snap = hotfix_snapshot([BACK_MERGE], releases=())
        self.assertEqual(ps.plan(snap, board),
                         [ps.SetStatus(70, "In progress", "Ready", "PVTI_n70", "I_70"),
                          ps.SetStatus(72, "Integrated", "Ready", "PVTI_n72", "I_72")])

    def test_a_catch_up_pr_from_dev_is_no_ticket_pr(self):
        # The catch-up PR into a sprint branch carries `Refs #<back-merge issue>`; a closing
        # keyword in it, for the back-merge or a sprint ticket, moves nothing either.
        for body in ("Refs #72", "Closes #72", "Refs #72\n\nCloses #81"):
            for state in ("OPEN", "MERGED"):
                for base in (SPRINT, PROTO):
                    with self.subTest(body=body, state=state, base=base):
                        catch_up = pr(102, state, base, "dev", body)
                        snap = hotfix_snapshot([HOTFIX_PR, BACK_MERGE, catch_up])
                        self.assertEqual(self.status(snap, 72), "Integrated")
                        self.assertEqual(self.status(snap, 81), "Ready")
                        self.assertFalse(ps.resolved_by_merge(snap.tickets[81],
                                                              snap.sprints[0], snap))

    def test_a_merged_catch_up_pr_resolves_no_ticket_of_the_closing_sprint(self):
        catch_up = pr(102, "MERGED", SPRINT, "dev", "Refs #72\n\nCloses #82")
        snap = snapshot([*RESOLVED[:1], catch_up, pr(90, "MERGED", "dev", SPRINT)])
        actions = ps.plan(snap, None)
        self.assertEqual(actions[-1], ps.CloseSprint(80, 90, (81,)))
        self.assertEqual(actions[0].number, 82)
        self.assertIsInstance(actions[0], ps.MoveToBacklog)

    def test_a_normal_milestone_named_hotfix_keeps_the_release_rules(self):
        # Only a milestone holding a `hotfix/X.Y.Z-` ticket of its own version is a hotfix
        # milestone: a feature milestone about hotfixes closes on the usual rules.
        title = "M15 — Hotfix lane and release standards (v0.22.0)"
        snap = milestone_snapshot([pr(7, "MERGED", "dev", "fix/x", "Closes #5")],
                                  issues={5: issue(5)}, releases=["v0.22.0"])
        snap.open_milestones[0]["title"] = title
        self.assertEqual(ps.plan(snap, None), [ps.CloseMilestone(4, title, (5,), "v0.22.0")])
        stale = {71: issue(71, "CLOSED", f"**Ticket branch**: `{HOTFIX}`"),
                 72: issue(72, body=BACK_MERGE_LINE)}
        snap = hotfix_snapshot([HOTFIX_PR], releases=["v3.6.1"], tickets=stale)
        snap.open_milestones[0]["title"] = "M07 — Hotfix notes link (v3.6.1)"
        actions = ps.plan(snap, None)
        self.assertEqual(len(actions), 1)
        self.assertIsInstance(actions[0], ps.KeepMilestoneOpen)


class MilestoneVersionTest(unittest.TestCase):
    def test_reads_the_version_first_or_last(self):
        cases = {
            "v3.6.1: Policy and verdict hardening": "v3.6.1",
            "v3.7.0 Upstream practices": "v3.7.0",
            "Policy and verdict hardening (v3.6.1)": "v3.6.1",
            "Sprint flow v3.3.0 notes": None,
            "v3.6: Short": None,
        }
        for title, version in cases.items():
            with self.subTest(title=title):
                self.assertEqual(ps.milestone_version(title), version)

    def test_a_release_closes_a_version_first_milestone(self):
        snap = milestone_snapshot([pr(7, "MERGED", "dev", "fix/x", "Closes #5")],
                                  releases=["v3.6.1"])
        snap.open_milestones[0]["title"] = "v3.6.1: Patch"
        self.assertEqual(ps.plan(snap, None),
                         [ps.CloseMilestone(4, "v3.6.1: Patch", (5,), "v3.6.1")])


M6 = "M06 Upstream practices (v3.7.0)"
M6_DASH = "M06 — Upstream practices (v3.7.0)"
FORM = ("`M<nn> — <Description> (vX.Y.Z)` (or the earlier `M<nn> <Description> (vX.Y.Z)`), "
        "or for a hotfix `Hotfix vX.Y.Z — <Summary>`")


class MilestoneNameTest(unittest.TestCase):
    """Milestones are named `M<nn> — <Description> (vX.Y.Z)` (#126, #419), the number
    zero-padded to two digits so titles sort in release order as text (#271); the earlier
    `M<nn> <Description> (vX.Y.Z)` is still accepted (template ADR 0035)."""

    def test_the_form_names_the_dash_and_the_earlier_form(self):
        self.assertEqual(ps.MILESTONE_FORM, FORM)

    def test_names_each_nonconforming_open_milestone(self):
        titles = [M6, M6_DASH, "v3.6.1: Policy and verdict hardening", "Patch (v3.6.1)",
                  "M07 Review loop", "M08 (v3.9.0)", "M9 Unpadded (v3.10.0)", "M08 — (v3.9.0)",
                  "M9 — Unpadded (v3.10.0)", "M06 — Upstream practices"]
        snap = snapshot(open_milestones=[{"number": n, "title": t, "issues": []}
                                         for n, t in enumerate(titles, 1)])
        warnings = ps.milestone_name_warnings(snap)
        self.assertEqual(len(warnings), 8)
        for title in titles[2:]:
            with self.subTest(title=title):
                self.assertTrue(any(repr(title) in line and FORM in line for line in warnings),
                                warnings)
        self.assertFalse(any(repr(M6) in line or repr(M6_DASH) in line for line in warnings))

    def test_suggests_the_padded_title_for_a_one_digit_number(self):
        snap = snapshot(open_milestones=[{"number": 1, "title": "M6 Upstream practices (v3.7.0)",
                                          "issues": []}])
        self.assertEqual(ps.milestone_name_warnings(snap), [
            f"Milestone 'M6 Upstream practices (v3.7.0)' is not named {FORM}; "
            "rename it to 'M06 Upstream practices (v3.7.0)'."])

    def test_the_padded_title_keeps_the_dash(self):
        snap = snapshot(open_milestones=[{"number": 1, "title": "M6 — Upstream practices (v3.7.0)",
                                          "issues": []}])
        self.assertEqual(ps.milestone_name_warnings(snap), [
            f"Milestone 'M6 — Upstream practices (v3.7.0)' is not named {FORM}; "
            "rename it to 'M06 — Upstream practices (v3.7.0)'."])

    def test_no_suggestion_for_a_title_padding_does_not_fix(self):
        snap = snapshot(open_milestones=[{"number": 1, "title": "M7 Review loop", "issues": []}])
        self.assertEqual(ps.milestone_name_warnings(snap), [
            f"Milestone 'M7 Review loop' is not named {FORM}."])

    def test_conforming_milestones_get_no_warning(self):
        snap = snapshot(open_milestones=[{"number": 1, "title": M6, "issues": []},
                                         {"number": 2, "title": "M12 Review loop (v3.8.0)"},
                                         {"number": 3, "title": "M100 Next (v4.0.0)"},
                                         {"number": 4, "title": M6_DASH},
                                         {"number": 5, "title": "M100 — Next (v4.0.0)"}])
        self.assertEqual(ps.milestone_name_warnings(snap), [])

    def test_warns_when_open_milestones_mix_number_widths(self):
        snap = snapshot(open_milestones=[{"number": 1, "title": "M7 Review loop (v3.8.0)"},
                                         {"number": 2, "title": "M10 Next (v3.9.0)"},
                                         {"number": 3, "title": "v3.6.1: Patch"}])
        self.assertEqual(ps.milestone_width_warnings(snap), [
            "Open milestones mix number widths ('M7 Review loop (v3.8.0)', "
            "'M10 Next (v3.9.0)'), so their titles do not sort in release order; "
            "pad every number to the same width."])

    def test_same_width_milestones_get_no_width_warning(self):
        for titles in (["M07 A (v1.0.0)", "M10 B (v1.1.0)"], ["M100 A (v1.0.0)", "M101 B (v1.1.0)"],
                       ["M7 A (v1.0.0)", "M8 B (v1.1.0)", "v1.2.0: C"], []):
            with self.subTest(titles=titles):
                snap = snapshot(open_milestones=[{"number": n, "title": t}
                                                 for n, t in enumerate(titles, 1)])
                self.assertEqual(ps.milestone_width_warnings(snap), [])

    def test_release_matching_still_reads_unpadded_titles(self):
        self.assertEqual(ps.milestone_version("M6 Upstream practices (v3.7.0)"), "v3.7.0")

    def test_a_release_closes_an_m_numbered_milestone(self):
        snap = milestone_snapshot([pr(7, "MERGED", "dev", "fix/x", "Closes #5")],
                                  releases=["v3.7.0"])
        snap.open_milestones[0]["title"] = M6
        self.assertEqual(ps.milestone_version(M6), "v3.7.0")
        self.assertEqual(ps.plan(snap, None), [ps.CloseMilestone(4, M6, (5,), "v3.7.0")])


HOTFIX_NAME = "Hotfix v3.6.2 — Notes link"
CALVER_HOTFIX = "hotfix/0.26.45.1-build"
CALVER_NAME = "Hotfix v0.26.45.1 — Fix the build"
CALVER_BACK_MERGE_LINE = "**Ticket branch**: `chore/hotfix-0.26.45.1-into-dev`"


class HotfixMilestoneNameTest(unittest.TestCase):
    """A hotfix milestone takes no `M<nn>`, so it consumes no planned milestone number:
    `Hotfix v<version> — <Summary>`, the version of three or four parts (#613)."""

    def test_the_version_of_a_hotfix_title(self):
        cases = {HOTFIX_NAME: "v3.6.2", CALVER_NAME: "v0.26.45.1",
                 "M07 — Weekly release (v0.26.45.1)": "v0.26.45.1",
                 "v0.26.45.1: Patch": "v0.26.45.1",
                 "Hotfix v3.6 — Short": None, "Hotfix v0.26.45.1.2 — Five parts": None,
                 "Weekly v0.26.45.1.2 notes": None}
        for title, version in cases.items():
            with self.subTest(title=title):
                self.assertEqual(ps.milestone_version(title), version)

    def test_a_hotfix_title_is_a_milestone_name(self):
        for title in (HOTFIX_NAME, CALVER_NAME, "M07 — Weekly release (v0.26.45.1)"):
            with self.subTest(title=title):
                self.assertTrue(ps.MILESTONE_NAME.match(title))
        for title in ("Hotfix 3.6.2 — Notes link", "Hotfix v3.6.2 - Notes link",
                      "Hotfix v3.6.2 — ", "Hotfix v3.6.2 —  Notes", "hotfix v3.6.2 — Notes",
                      "Hotfix v3.6.2 — Notes link (v3.6.2)", "M07 — Hotfix v3.6.2 — Notes"):
            with self.subTest(title=title):
                self.assertIsNone(ps.MILESTONE_NAME.match(title))

    def test_the_warning_names_the_hotfix_form(self):
        snap = snapshot(open_milestones=[{"number": 1, "title": HOTFIX_NAME, "issues": []},
                                         {"number": 2, "title": "Hotfix 3.6.2 — x"}])
        warnings = ps.milestone_name_warnings(snap)
        self.assertEqual(len(warnings), 1)
        self.assertIn("`Hotfix vX.Y.Z — <Summary>`", warnings[0])

    def test_a_hotfix_title_is_not_counted_in_the_width_warning(self):
        snap = snapshot(open_milestones=[{"number": 1, "title": "M07 A (v1.0.0)"},
                                         {"number": 2, "title": "Hotfix v1.0.1 — B"}])
        self.assertEqual(ps.milestone_width_warnings(snap), [])

    def test_the_tag_and_the_back_merge_close_a_hotfix_milestone(self):
        snap = hotfix_snapshot([HOTFIX_PR, BACK_MERGE])
        snap.open_milestones[0]["title"] = HOTFIX_NAME
        self.assertEqual(ps.plan(snap, None),
                         [ps.CloseMilestone(7, HOTFIX_NAME, (71, 72, 70), "v3.6.2")])

    def test_a_four_part_hotfix_closes_on_its_tag_and_back_merge(self):
        tickets = {71: issue(71, body=f"**Ticket branch**: `{CALVER_HOTFIX}`",
                             labels=["fix", "hotfix"]),
                   72: issue(72, body=CALVER_BACK_MERGE_LINE)}
        prs = [pr(100, "MERGED", "main", CALVER_HOTFIX, "Closes #71",
                  merged_at="2026-10-04T09:00:00Z"),
               pr(101, "MERGED", "dev", "main", "Closes #72", merged_at="2026-10-05T09:00:00Z")]
        snap = hotfix_snapshot(prs, releases=("v0.26.45.1",), tickets=tickets)
        snap.open_milestones[0]["title"] = CALVER_NAME
        self.assertEqual(ps.back_merge_issues(snap.open_milestones[0], "v0.26.45.1", snap), [72])
        self.assertEqual(ps.plan(snap, None),
                         [ps.CloseMilestone(7, CALVER_NAME, (71, 72, 70), "v0.26.45.1")])

    def test_a_four_part_tag_and_branches_are_read(self):
        self.assertTrue(ps.RELEASE_TAG.match("v0.26.45.1"))
        self.assertIsNone(ps.RELEASE_TAG.match("v0.26.45.1.2"))
        self.assertTrue(ps.HOTFIX_BRANCH.match(CALVER_HOTFIX))
        self.assertTrue(ps.BACK_MERGE_BRANCH.match("chore/hotfix-0.26.45.1-into-dev"))


RELEASE_BRANCH = "chore/release-3.7.0"
DAY1, DAY2, DAY3 = "2026-10-01T09:00:00Z", "2026-10-02T09:00:00Z", "2026-10-03T09:00:00Z"


def release_snapshot(prs=(), releases=("v3.7.0",), sprint_prs=None, release_body="", **extra):
    """Closed sprint #80 on SPRINT: ticket #81 closed by the sprint PR, release issue #83 linked
    under it afterwards, all in milestone #4 (M6). `sprint_prs` replaces the sprint PR #90
    merged into `dev`; `release_body` is #83's body; `extra` sets other snapshot fields (the
    default branch)."""
    if sprint_prs is None:
        sprint_prs = (pr(90, "MERGED", "dev", SPRINT, merged_at=DAY2),)
    tickets = {81: issue(81, "CLOSED"), 83: issue(83, body=release_body)}
    sprint = issue(80, "CLOSED", f"**Sprint branch**: `{SPRINT}`", ["sprint"], tickets)
    return snapshot([*sprint_prs, *prs], tickets=tickets, sprint=sprint,
                    releases=frozenset(releases), milestone_issues={80: sprint, **tickets},
                    open_milestones=[{"number": 4, "title": M6, "issues": [80, 81, 83]}],
                    **extra)


class ReleaseIssueTest(unittest.TestCase):
    """The release issue is the last ticket of its sprint, even a closed one (#139)."""

    BUMP = pr(95, "MERGED", "dev", RELEASE_BRANCH, "Closes #83")

    def test_a_release_closes_an_integrated_ticket_of_a_closed_sprint(self):
        self.assertEqual(ps.plan(release_snapshot([self.BUMP]), None),
                         [ps.CloseMilestone(4, M6, (83,), "v3.7.0")])

    def test_the_ticket_closes_before_the_milestone_with_the_release_comment(self):
        gh = FakeGitHub()
        with redirect_stdout(StringIO()):
            ps.execute(ps.plan(release_snapshot([self.BUMP]), None), gh, True, True)
        self.assertEqual(gh.writes, [("close", 83, "Completed: released in v3.7.0."),
                                     ("milestone", 4)])

    def test_a_ticket_not_integrated_keeps_the_milestone_open(self):
        open_bump = pr(95, "OPEN", "dev", RELEASE_BRANCH, "Closes #83")
        for prs, status in (((), "Ready"), ((open_bump,), "In review")):
            with self.subTest(status=status):
                actions = ps.plan(release_snapshot(prs), None)
                self.assertEqual(len(actions), 1)
                self.assertIsInstance(actions[0], ps.KeepMilestoneOpen)
                self.assertIn(f"#83 ({status})", actions[0].reason)

    def test_an_unreleased_milestone_closes_nothing(self):
        self.assertEqual(ps.plan(release_snapshot([self.BUMP], releases=()), None), [])


class DefaultBranchReleaseTest(unittest.TestCase):
    """A release counts once its tag is on the default branch, and a merged PR into the default
    branch naming the release issue completes it without a bump PR (#421, #424)."""

    RELEASE_PR = pr(96, "MERGED", "main", "dev", "Refs #83", merged_at=DAY3)
    BOARD = {("Issue", 83): ps.BoardItem("PVTI_n83", "In progress")}
    # The release issue's `**Ticket branch**:` line names the milestone's release branch.
    RELEASE_BODY = f"**Ticket branch**: `{RELEASE_BRANCH}`"
    PATCH_RELEASE = issue(5, body="**Ticket branch**: `chore/release-v3.6.1`")

    def released(self, prs, **extra):
        return release_snapshot(prs, release_body=self.RELEASE_BODY, default_branch="main",
                                **extra)

    def test_a_tag_not_on_the_default_branch_keeps_the_milestone_open_and_says_so(self):
        snap = release_snapshot([ReleaseIssueTest.BUMP], releases=(), default_branch="main",
                                unreachable=frozenset({"v3.7.0"}))
        actions = ps.plan(snap, None)
        self.assertEqual(actions, [ps.ReleaseNotOnDefaultBranch(4, M6, "v3.7.0", "main")])
        gh = FakeGitHub()
        with redirect_stdout(StringIO()):
            lines = ps.execute(actions, gh, True, True)
        self.assertEqual(gh.writes, [])
        self.assertEqual(lines, [f"Milestone {M6!r}: tagged v3.7.0 but not yet on main"])

    def test_a_refs_release_pr_into_the_default_branch_completes_the_release_issue(self):
        snap = self.released([self.RELEASE_PR])
        self.assertEqual(ps.plan(snap, None), [ps.CloseMilestone(4, M6, (83,), "v3.7.0")])
        self.assertEqual(ps.plan(snap, self.BOARD)[0],
                         ps.SetStatus(83, "Integrated", "In progress", "PVTI_n83", "I_83"))

    def test_a_standalone_release_issue_is_completed_by_the_release_pr(self):
        snap = milestone_snapshot([pr(96, "MERGED", "main", "dev", "Refs #5")],
                                  issues={5: self.PATCH_RELEASE}, releases=["v3.6.1"],
                                  default_branch="main")
        self.assertEqual(ps.plan(snap, None), [ps.CloseMilestone(4, PATCH, (5,), "v3.6.1")])

    def test_a_refs_hotfix_into_the_default_branch_completes_nothing(self):
        # Only the release PR from the integration branch counts: `Refs #6` is partial work.
        prs = [pr(96, "MERGED", "main", "dev", "Refs #5"),
               pr(97, "MERGED", "main", "fix/partial-6", "Refs #6")]
        snap = milestone_snapshot(prs, issues={5: self.PATCH_RELEASE, 6: issue(6)},
                                  releases=["v3.6.1"], default_branch="main")
        actions = ps.plan(snap, None)
        self.assertEqual(len(actions), 1)
        self.assertIsInstance(actions[0], ps.KeepMilestoneOpen)
        self.assertIn("#6", actions[0].reason)
        self.assertNotIn("#5", actions[0].reason)

    def test_the_release_pr_completes_only_the_release_issue(self):
        # An issue the release PR names that is not the milestone's release issue stays open.
        for body in ("", "**Ticket branch**: `feat/ticket-4.2-x`",
                     "**Ticket branch**: `chore/release-3.6.9`"):
            with self.subTest(body=body):
                snap = release_snapshot([self.RELEASE_PR], release_body=body,
                                        default_branch="main")
                actions = ps.plan(snap, None)
                self.assertIsInstance(actions[0], ps.KeepMilestoneOpen)
                self.assertIn("#83 (In progress)", actions[0].reason)

    def test_the_release_pr_completes_nothing_until_the_release_counts(self):
        snap = self.released([self.RELEASE_PR], releases=(), unreachable=frozenset({"v3.7.0"}))
        kept = [ps.ReleaseNotOnDefaultBranch(4, M6, "v3.7.0", "main")]
        self.assertEqual(ps.plan(snap, None), kept)
        self.assertEqual(ps.plan(snap, self.BOARD), kept)  # #83 stays In progress

    def test_a_refs_pr_into_another_branch_does_not_complete_it(self):
        snap = release_snapshot([pr(96, "MERGED", "dev", "docs/notes", "Refs #83")],
                                default_branch="main")
        actions = ps.plan(snap, None)
        self.assertIsInstance(actions[0], ps.KeepMilestoneOpen)
        self.assertIn("#83 (In progress)", actions[0].reason)

    def test_a_closes_bump_pr_into_dev_still_completes_it(self):
        snap = release_snapshot([ReleaseIssueTest.BUMP], default_branch="main")
        self.assertEqual(ps.plan(snap, None), [ps.CloseMilestone(4, M6, (83,), "v3.7.0")])


class ClosedSprintNotInDevTest(unittest.TestCase):
    """A closed sprint's Integrated ticket is released only when its work reached `dev`."""

    TICKET_PR = pr(94, "MERGED", SPRINT, "feat/ticket-4.3-x", "Closes #83", merged_at=DAY1)

    def assert_kept_open(self, snap):
        actions = ps.plan(snap, None)
        self.assertEqual(len(actions), 1)
        self.assertIsInstance(actions[0], ps.KeepMilestoneOpen)
        self.assertIn("#83 (Integrated)", actions[0].reason)
        return actions

    def test_an_abandoned_sprint_keeps_the_milestone_open(self):
        closed = (pr(90, "CLOSED", "dev", SPRINT),)
        self.assert_kept_open(release_snapshot([self.TICKET_PR], sprint_prs=closed))

    def test_a_prototype_sprint_closed_before_its_prototype_merged_keeps_it_open(self):
        into_proto = (pr(90, "MERGED", PROTO, SPRINT, merged_at=DAY2),)
        self.assert_kept_open(release_snapshot([self.TICKET_PR], sprint_prs=into_proto))
        earlier = pr(96, "MERGED", "dev", PROTO, merged_at=DAY1)
        self.assert_kept_open(release_snapshot([self.TICKET_PR, earlier], sprint_prs=into_proto))

    def test_a_prototype_merged_into_dev_releases_the_ticket(self):
        into_proto = (pr(90, "MERGED", PROTO, SPRINT, merged_at=DAY2),)
        shipped = pr(96, "MERGED", "dev", PROTO, merged_at=DAY3)
        self.assertEqual(ps.plan(release_snapshot([self.TICKET_PR, shipped],
                                                  sprint_prs=into_proto), None),
                         [ps.CloseMilestone(4, M6, (83,), "v3.7.0")])

    def test_a_merged_sprint_releases_a_ticket_merged_into_the_sprint_branch(self):
        self.assertEqual(ps.plan(release_snapshot([self.TICKET_PR]), None),
                         [ps.CloseMilestone(4, M6, (83,), "v3.7.0")])

    def test_a_ticket_merged_into_dev_is_released_under_an_abandoned_sprint(self):
        closed = (pr(90, "CLOSED", "dev", SPRINT),)
        self.assertEqual(ps.plan(release_snapshot([ReleaseIssueTest.BUMP], sprint_prs=closed),
                                 None),
                         [ps.CloseMilestone(4, M6, (83,), "v3.7.0")])

    def test_a_ticket_merged_after_its_sprint_reached_dev_keeps_the_milestone_open(self):
        late = pr(94, "MERGED", SPRINT, "feat/ticket-4.3-x", "Closes #83", merged_at=DAY3)
        actions = self.assert_kept_open(release_snapshot([late]))
        self.assertIn("PR #94", actions[0].reason)
        self.assertIn("after", actions[0].reason)

    def test_a_ticket_merged_after_the_prototype_reached_dev_keeps_it_open(self):
        into_proto = (pr(90, "MERGED", PROTO, SPRINT, merged_at=DAY1),)
        shipped = pr(96, "MERGED", "dev", PROTO, merged_at=DAY2)
        late = pr(94, "MERGED", SPRINT, "feat/ticket-4.3-x", "Closes #83", merged_at=DAY3)
        actions = self.assert_kept_open(release_snapshot([late, shipped], sprint_prs=into_proto))
        self.assertIn("PR #94", actions[0].reason)

    def test_a_ticket_merged_at_the_time_its_sprint_reached_dev_is_released(self):
        same = pr(94, "MERGED", SPRINT, "feat/ticket-4.3-x", "Closes #83", merged_at=DAY2)
        self.assertEqual(ps.plan(release_snapshot([same]), None),
                         [ps.CloseMilestone(4, M6, (83,), "v3.7.0")])

    def test_an_unknown_merge_time_keeps_the_milestone_open_and_names_the_cause(self):
        unknown = pr(94, "MERGED", SPRINT, "feat/ticket-4.3-x", "Closes #83")
        cases = {
            "PR #94": release_snapshot([unknown]),
            "PR #90": release_snapshot([self.TICKET_PR],
                                       sprint_prs=(pr(90, "MERGED", "dev", SPRINT),)),
            "prototype PR #96": release_snapshot(
                [self.TICKET_PR, pr(96, "MERGED", "dev", PROTO, merged_at="yesterday")],
                sprint_prs=(pr(90, "MERGED", PROTO, SPRINT, merged_at=DAY1),)),
        }
        for named, snap in cases.items():
            with self.subTest(named=named):
                actions = self.assert_kept_open(snap)
                self.assertIn(named, actions[0].reason)
                self.assertIn("unknown", actions[0].reason)


class FakeGitHub:
    """Records writes instead of reaching GitHub."""

    def __init__(self):
        self.writes = []

    def add_item(self, node_id):
        self.writes.append(("add", node_id))
        return f"PVTI_{node_id}"

    def set_status(self, item_id, status):
        self.writes.append(("status", item_id, status))

    def close_issue(self, number, comment):
        self.writes.append(("close", number, comment))

    def close_milestone(self, number):
        self.writes.append(("milestone", number))

    def remove_sub_issue(self, parent_node_id, node_id):
        self.writes.append(("unlink", parent_node_id, node_id))

    def add_sub_issue(self, sprint, database_id):
        self.writes.append(("link", sprint, database_id))

    def set_pull_request(self, item_id, text):
        self.writes.append(("pull request", item_id, text))

    def pull_request_field(self):
        return None

    # Orphan PR adoption (#619): `adopted` holds the tickets any run created, so two runs that
    # share it see each other's writes, as two runs against one repository do.
    adopted = None

    def adopted_ticket(self, milestone, pr_number, head):
        for number, (body, found_milestone) in sorted((self.adopted or {}).items()):
            if found_milestone == milestone and (
                    ps.adoption_marker("acme/app", pr_number) in body
                    or ps.branch_line(body) == head):
                return number
        return None

    def create_issue(self, title, body, milestone):
        if self.adopted is None:
            self.adopted = {}
        number = 900 + len(self.adopted)
        self.adopted[number] = (body, milestone)
        self.writes.append(("create", title, body, milestone))
        return number, 5000 + number

    def comment(self, number, body):
        self.writes.append(("comment", number, body))


ACTIONS = [
    ps.SetStatus(81, "Integrated", "In progress", "PVTI_81"),
    ps.SetStatus(82, "Ready", None, None, "I_82"),
    ps.CloseSprint(80, 90, (81,)),
    ps.CloseMilestone(2, "M1 (v0.3.0)"),
]


class ExecuteTest(unittest.TestCase):
    def run_execute(self, apply, close_merged):
        gh = FakeGitHub()
        with redirect_stdout(StringIO()):
            lines = ps.execute(ACTIONS, gh, apply, close_merged)
        return gh.writes, "\n".join(lines)

    def test_a_dry_run_writes_nothing(self):
        writes, output = self.run_execute(apply=False, close_merged=True)
        self.assertEqual(writes, [])
        self.assertIn("#81: In progress -> Integrated", output)
        self.assertIn("#82: not on the board -> Ready", output)

    def test_apply_adds_missing_items_then_sets_their_status(self):
        writes, _ = self.run_execute(apply=True, close_merged=True)
        self.assertEqual(writes[:3], [("status", "PVTI_81", "Integrated"), ("add", "I_82"),
                                      ("status", "PVTI_I_82", "Ready")])

    def test_close_merged_closes_tickets_before_their_sprint(self):
        writes, _ = self.run_execute(apply=True, close_merged=True)
        closed = [(w[1], w[2]) for w in writes if w[0] == "close"]
        self.assertEqual([n for n, _ in closed], [81, 80])
        self.assertTrue(all("#90" in comment for _, comment in closed))
        self.assertIn(("milestone", 2), writes)

    def test_without_close_merged_the_close_commands_are_printed(self):
        # A local run leaves closing to `gh issue close`, which asks the user first.
        writes, output = self.run_execute(apply=True, close_merged=False)
        self.assertFalse([w for w in writes if w[0] in ("close", "milestone")])
        self.assertIn("gh issue close 81 --comment", output)
        self.assertIn("gh issue close 80 --comment", output)
        self.assertIn("gh api -X PATCH 'repos/{owner}/{repo}/milestones/2' -f state=closed",
                      output)

    def test_printed_close_commands_round_trip_through_a_shell(self):
        _, output = self.run_execute(apply=False, close_merged=False)
        commands = [line.strip() for line in output.splitlines()
                    if line.strip().startswith("gh ")]
        closes = [shlex.split(c) for c in commands if c.startswith("gh issue close")]
        for command in commands:
            # Pasted into a shell, a backtick inside double quotes runs a command.
            self.assertEqual(command, shlex.join(shlex.split(command)))
        self.assertEqual(len(closes), 2)
        for words in closes:
            self.assertEqual(words[:3], ["gh", "issue", "close"])
            self.assertEqual(words[4], "--comment")
            self.assertEqual(words[5], ps.close_comment(90))
            self.assertIn("`dev`", words[5])
        patch = [shlex.split(c) for c in commands if c.startswith("gh api")]
        self.assertEqual(patch, [["gh", "api", "-X", "PATCH",
                                  "repos/{owner}/{repo}/milestones/2", "-f", "state=closed"]])

    def test_an_item_added_by_this_run_is_reported_as_added(self):
        _, output = self.run_execute(apply=True, close_merged=True)
        self.assertIn("#82: added to the board -> Ready", output)
        self.assertNotIn("#82: not on the board", output)
        self.assertIn("#81: In progress -> Integrated", output)

    def test_a_dry_run_notes_that_the_board_listing_may_lag(self):
        _, output = self.run_execute(apply=False, close_merged=True)
        self.assertIn("#82: not on the board -> Ready", output)
        self.assertIn("may lag", output)


class ReleaseExecuteTest(unittest.TestCase):
    RELEASE = [ps.CloseMilestone(4, PATCH, (5,), "v3.6.1"),
               ps.KeepMilestoneOpen(6, "Next (v3.7.0)", "#9 (Ready) is still open")]

    def run_execute(self, apply, close_merged):
        gh = FakeGitHub()
        with redirect_stdout(StringIO()):
            lines = ps.execute(self.RELEASE, gh, apply, close_merged)
        return gh.writes, "\n".join(lines)

    def test_close_merged_closes_released_issues_before_their_milestone(self):
        writes, _ = self.run_execute(apply=True, close_merged=True)
        self.assertEqual([w[:2] for w in writes], [("close", 5), ("milestone", 4)])
        self.assertIn("v3.6.1", writes[0][2])

    def test_without_close_merged_the_commands_are_printed_shell_safe(self):
        writes, output = self.run_execute(apply=True, close_merged=False)
        self.assertEqual(writes, [])
        commands = [line.strip() for line in output.splitlines() if line.strip().startswith("gh ")]
        self.assertEqual(shlex.split(commands[0])[:4], ["gh", "issue", "close", "5"])
        for command in commands:
            self.assertEqual(command, shlex.join(shlex.split(command)))

    def test_a_kept_milestone_says_why(self):
        _, output = self.run_execute(apply=False, close_merged=True)
        self.assertIn("Milestone 'Next (v3.7.0)': released but kept open: #9 (Ready) is still open",
                      output)


PROTO = "proto/a"


class PrototypeTest(unittest.TestCase):
    """Prototype mode (template ADR 0008): sprint PRs go into `proto/<name>`, which reaches
    `dev` in one PR whose head is the prototype branch."""

    def board(self, **statuses):
        return {("Issue", int(n[1:])): ps.BoardItem(f"PVTI_{n}", s) for n, s in statuses.items()}

    def plan(self, *prs, board=None):
        return ps.plan(snapshot(prs, [SPRINT, TICKET, PROTO]), board)

    def test_an_open_sprint_pr_into_a_prototype_is_in_review(self):
        actions = self.plan(pr(7, "MERGED", SPRINT, TICKET), pr(90, "OPEN", PROTO, SPRINT),
                            board=self.board(n80="In progress", n81="Integrated", n82="Ready"))
        self.assertEqual(actions, [ps.SetStatus(80, "In review", "In progress", "PVTI_n80",
                                                "I_80")])

    def test_a_draft_sprint_pr_into_a_prototype_is_in_progress(self):
        snap = snapshot([pr(90, "OPEN", PROTO, SPRINT, draft=True)], [SPRINT])
        self.assertEqual(ps.sprint_status(snap.sprints[0], snap), "In progress")

    def test_a_merged_sprint_pr_into_a_prototype_integrates_without_closing(self):
        actions = self.plan(pr(7, "MERGED", SPRINT, TICKET), pr(90, "MERGED", PROTO, SPRINT),
                            board=self.board(n80="In review", n81="Integrated", n82="Ready"))
        self.assertEqual(actions, [ps.SetStatus(80, "Integrated", "In review", "PVTI_n80",
                                                "I_80")])
        self.assertEqual(self.plan(pr(90, "MERGED", PROTO, SPRINT)), [])

    def test_the_tickets_of_a_prototype_sprint_keep_the_ticket_rules(self):
        board = self.board(n80="Integrated", n81="Integrated", n82="Ready")
        self.assertEqual(self.plan(pr(7, "MERGED", SPRINT, TICKET),
                                   pr(90, "MERGED", PROTO, SPRINT), board=board), [])

    def test_an_open_prototype_pr_into_dev_closes_nothing(self):
        actions = self.plan(pr(90, "MERGED", PROTO, SPRINT),
                            pr(95, "OPEN", "dev", PROTO, "Closes #80, closes #81"),
                            board=self.board(n80="Integrated", n81="In progress", n82="Ready"))
        # A prototype PR is not a ticket PR, even when it names the tickets.
        self.assertEqual(actions, [])

    def test_a_merged_prototype_closes_its_sprints_and_their_open_tickets(self):
        actions = self.plan(*RESOLVED, pr(90, "MERGED", PROTO, SPRINT, merged_at=DAY1),
                            pr(95, "MERGED", "dev", PROTO, merged_at=DAY2))
        self.assertEqual(actions, [ps.CloseSprint(80, 95, (81, 82), PROTO)])

    def test_a_prototype_merged_at_the_same_time_as_the_sprint_closes_it(self):
        actions = self.plan(*RESOLVED, pr(90, "MERGED", PROTO, SPRINT, merged_at=DAY1),
                            pr(95, "MERGED", "dev", PROTO, merged_at=DAY1))
        self.assertEqual(actions, [ps.CloseSprint(80, 95, (81, 82), PROTO)])

    def test_a_sprint_merged_into_a_prototype_after_its_dev_merge_stays_open(self):
        # PR #95 merged proto/a into dev; later sprint PR #96 merged into proto/a.
        snap = snapshot([pr(95, "MERGED", "dev", PROTO, merged_at=DAY1),
                         pr(96, "MERGED", PROTO, SPRINT, merged_at=DAY2)], [SPRINT, PROTO])
        self.assertEqual([a for a in ps.plan(snap, None)
                          if isinstance(a, ps.CloseSprint)], [])
        self.assertEqual(ps.sprint_status(snap.sprints[0], snap), "Integrated")

    def test_the_next_prototype_merge_closes_a_later_sprint_and_is_named(self):
        actions = self.plan(*RESOLVED, pr(95, "MERGED", "dev", PROTO, merged_at=DAY1),
                            pr(96, "MERGED", PROTO, SPRINT, merged_at=DAY2),
                            pr(97, "MERGED", "dev", PROTO, merged_at=DAY3))
        self.assertEqual(actions, [ps.CloseSprint(80, 97, (81, 82), PROTO)])

    def test_the_earliest_prototype_merge_after_the_sprint_is_named(self):
        # #98 merged first though it has the higher number; #97 merged later.
        actions = self.plan(*RESOLVED, pr(90, "MERGED", PROTO, SPRINT, merged_at=DAY1),
                            pr(97, "MERGED", "dev", PROTO, merged_at=DAY3),
                            pr(98, "MERGED", "dev", PROTO, merged_at=DAY2))
        self.assertEqual(actions, [ps.CloseSprint(80, 98, (81, 82), PROTO)])

    def test_an_unknown_merge_time_closes_nothing_and_says_why(self):
        cases = {
            "sprint PR #90": (pr(90, "MERGED", PROTO, SPRINT),
                              pr(95, "MERGED", "dev", PROTO, merged_at=DAY2)),
            "prototype PR #95": (pr(90, "MERGED", PROTO, SPRINT, merged_at=DAY1),
                                 pr(95, "MERGED", "dev", PROTO)),
            "prototype PR #95 ": (pr(90, "MERGED", PROTO, SPRINT, merged_at=DAY1),
                                  pr(95, "MERGED", "dev", PROTO, merged_at="yesterday")),
        }
        for named, prs in cases.items():
            with self.subTest(named=named):
                actions = self.plan(*prs)
                self.assertFalse([a for a in actions if isinstance(a, ps.CloseSprint)])
                self.assertEqual(len(actions), 1)
                self.assertEqual(actions[0].sprint, 80)
                self.assertIn(named.strip(), actions[0].reason)
                with redirect_stdout(StringIO()):
                    lines = ps.execute(actions, FakeGitHub(), apply=True, close_merged=True)
                self.assertIn("Sprint #80: not closed", lines[0])
                self.assertIn(named.strip(), lines[0])

    def test_another_prototype_merging_closes_nothing(self):
        actions = self.plan(pr(90, "MERGED", PROTO, SPRINT), pr(96, "MERGED", "dev", "proto/b"))
        self.assertEqual(actions, [])

    def test_a_prototype_lifecycle_ends_with_the_sprint_closed(self):
        stages = [
            ([pr(90, "OPEN", PROTO, SPRINT)], "In review"),
            ([pr(90, "MERGED", PROTO, SPRINT)], "Integrated"),
            ([pr(90, "MERGED", PROTO, SPRINT), pr(95, "OPEN", "dev", PROTO)], "Integrated"),
        ]
        for prs, status in stages:
            snap = snapshot(prs, [SPRINT, PROTO])
            with self.subTest(status=status):
                self.assertEqual(ps.sprint_status(snap.sprints[0], snap), status)
                self.assertFalse([a for a in ps.plan(snap, None)
                                  if isinstance(a, ps.CloseSprint)])
        merged = snapshot([*RESOLVED, pr(90, "MERGED", PROTO, SPRINT, merged_at=DAY1),
                           pr(95, "MERGED", "dev", PROTO, merged_at=DAY2)])
        self.assertEqual(ps.plan(merged, None), [ps.CloseSprint(80, 95, (81, 82), PROTO)])
        tickets = {81: issue(81, "CLOSED"), 82: issue(82, "CLOSED")}
        closed = snapshot([pr(90, "MERGED", PROTO, SPRINT), pr(95, "MERGED", "dev", PROTO)],
                          tickets=tickets, sprint=issue(80, "CLOSED", labels=["sprint"],
                                                         subs=[81, 82]))
        self.assertEqual(ps.plan(closed, self.board(n80="Done", n81="Done", n82="Done")), [])

    def run_execute(self, apply, close_merged):
        gh = FakeGitHub()
        with redirect_stdout(StringIO()):
            lines = ps.execute([ps.CloseSprint(80, 95, (81,), PROTO)], gh, apply, close_merged)
        return gh.writes, "\n".join(lines)

    def test_closing_a_prototype_sprint_names_the_prototype_pr(self):
        writes, output = self.run_execute(apply=True, close_merged=True)
        self.assertEqual([w[1] for w in writes], [81, 80])
        for _, _, comment in writes:
            self.assertIn("#95", comment)
            self.assertIn(f"`{PROTO}`", comment)
        self.assertIn("PR #95", output)

    def test_without_close_merged_prototype_close_commands_are_printed_shell_safe(self):
        writes, output = self.run_execute(apply=True, close_merged=False)
        self.assertEqual(writes, [])
        commands = [line.strip() for line in output.splitlines()
                    if line.strip().startswith("gh ")]
        self.assertEqual(len(commands), 2)
        for command in commands:
            self.assertEqual(command, shlex.join(shlex.split(command)))
            self.assertEqual(shlex.split(command)[5], ps.close_comment(95, PROTO))


class FakeRepository(FakeGitHub):
    """A repository whose sprint #80 merged into `dev`, with ticket #81 still open."""

    def snapshot(self):
        tickets = {81: issue(81)}
        sprint = issue(80, body=f"**Sprint branch**: `{SPRINT}`", labels=["sprint"], subs=[81])
        prs = [pr(7, "MERGED", SPRINT, "fix/invoice", "Closes #81"),
               pr(90, "MERGED", "dev", SPRINT)]
        return ps.Snapshot([sprint], tickets, prs)

    def board(self):
        raise AssertionError("the board must not be read")


class MainTest(unittest.TestCase):
    def run_main(self, argv, env, gh_output=None, number=None):
        fake = FakeRepository()
        self.github_args, self.github_kwargs = [], []

        def github(*args, **kwargs):
            self.github_args.append(args)
            self.github_kwargs.append(kwargs)
            return fake

        out, err = StringIO(), StringIO()
        workdir = tempfile.mkdtemp()  # no .agents/config.json: no project number
        self.addCleanup(os.rmdir, workdir)
        cwd = os.getcwd()
        os.chdir(workdir)
        self.addCleanup(os.chdir, cwd)
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(ps, "GitHub", github), \
                mock.patch.object(ps, "_gh", side_effect=gh_output or AssertionError), \
                redirect_stdout(out), redirect_stderr(err):
            if number is None:
                code = ps.main(argv)
            else:
                with mock.patch.object(ps, "project_number", return_value=number):
                    code = ps.main(argv)
        return code, fake.writes, out.getvalue() + err.getvalue()

    def test_without_project_token_the_workflow_still_closes_merged_sprints(self):
        code, writes, output = self.run_main(
            ["--apply", "--close-merged"],
            {"GITHUB_ACTIONS": "true", "GITHUB_REPOSITORY": "acme/app", "GITHUB_TOKEN": "t"})
        self.assertEqual(code, 0, output)
        self.assertEqual([w[1] for w in writes if w[0] == "close"], [81, 80])
        self.assertIn("::warning::PROJECT_TOKEN is not set", output)

    def test_a_local_run_without_apply_writes_nothing(self):
        def gh(*args):
            if args[0] == "repo":
                return "acme/app"
            return "local-token"

        with mock.patch.object(ps, "project_number", return_value=3):
            fake_board = mock.patch.object(FakeRepository, "board", return_value={})
            with fake_board:
                code, writes, output = self.run_main([], {}, gh_output=gh)
        self.assertEqual(code, 0, output)
        self.assertEqual(writes, [])
        self.assertIn("gh issue close 80 --comment", output)
        self.assertIn("rerun with --apply", output)

    def test_a_nonconforming_milestone_is_named_as_a_warning(self):
        original = FakeRepository.snapshot

        def snapshot_with_milestones(fake):
            snap = original(fake)
            snap.open_milestones = [{"number": 4, "title": "v3.6.1: Patch", "issues": []},
                                    {"number": 5, "title": M6, "issues": []},
                                    {"number": 6, "title": "M10 Next (v3.8.0)", "issues": []},
                                    {"number": 7, "title": "M100 Later (v4.0.0)", "issues": []}]
            return snap

        with mock.patch.object(FakeRepository, "snapshot", snapshot_with_milestones):
            code, writes, output = self.run_main(
                ["--apply", "--close-merged"],
                {"GITHUB_ACTIONS": "true", "GITHUB_REPOSITORY": "acme/app", "GITHUB_TOKEN": "t"})
        self.assertEqual(code, 0, output)
        self.assertIn("::warning::Milestone 'v3.6.1: Patch'", output)
        self.assertNotIn(f"::warning::Milestone {M6!r}", output)
        self.assertIn("::warning::Open milestones mix number widths", output)
        # A warning changes nothing: only the merged sprint is closed.
        self.assertEqual([w[1] for w in writes], [81, 80])

    def local_gh(self, *args):
        return "acme/app" if args[0] == "repo" else "local-token"

    def test_project_and_owner_options_override_the_config(self):
        # The template repository's config has no project number; the option supplies it.
        with mock.patch.object(FakeRepository, "board", return_value={}):
            code, _, output = self.run_main(
                ["--project", "14", "--owner", "someone"],
                {"PROJECT_OWNER": "acme"}, gh_output=self.local_gh)
        self.assertEqual(code, 0, output)
        self.assertEqual(self.github_args, [("acme/app", "local-token", "local-token",
                                             "someone", 14)])

    def test_without_options_the_config_and_repository_owner_are_used(self):
        with mock.patch.object(FakeRepository, "board", return_value={}), \
                mock.patch.object(ps, "project_number", return_value=3):
            code, _, output = self.run_main([], {}, gh_output=self.local_gh)
        self.assertEqual(code, 0, output)
        self.assertEqual(self.github_args[0][3:], ("acme", 3))

    def test_the_counts_line_leads_the_output(self):
        with mock.patch.object(FakeRepository, "board", return_value={}), \
                mock.patch.object(FakeRepository, "board_counts", (4, 3, 2), create=True):
            code, _, output = self.run_main([], {}, gh_output=self.local_gh,
                                            number=3)
        self.assertEqual(code, 0, output)
        self.assertTrue(output.startswith(
            "Board: 4 item(s) listed, 3 with readable content, 2 for acme/app."), output)

    def test_an_unreadable_board_prints_no_changes_and_exits_non_zero(self):
        error = ps.SyncError("The token listed 2 item(s) but cannot read their content.")
        with mock.patch.object(FakeRepository, "board", side_effect=error):
            code, writes, output = self.run_main([], {}, gh_output=self.local_gh, number=3)
        self.assertEqual(code, 1)
        self.assertEqual(writes, [])
        self.assertIn("cannot read their content", output)
        self.assertNotIn("not on the board", output)
        self.assertNotIn("change(s)", output)


class ProjectNumberTest(unittest.TestCase):
    def config(self, content):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as handle:
            json.dump(content, handle)
        self.addCleanup(os.unlink, handle.name)
        return handle.name

    def test_reads_the_project_number_from_the_agent_config(self):
        self.assertEqual(ps.project_number(self.config({"github_project_number": 15})), 15)

    def test_a_missing_project_number_is_an_error(self):
        with self.assertRaises(ps.SyncError):
            ps.project_number(self.config({"github_project_name": "my-project"}))


class RetryTest(unittest.TestCase):
    """Transient transport errors are retried on idempotent requests only (#425)."""

    def setUp(self):
        self.gh = ps.GitHub("acme/app", "t")
        self.sleeps = []
        self.gh.sleep = self.sleeps.append
        self.attempts = 0

    def call(self, outcomes, fn=None):
        """Run fn (default: a GET) with urlopen answering from `outcomes` in order.

        An outcome is bytes (a full body), an exception to raise from urlopen, or
        ("read", exception) to raise it while reading the body.
        """
        outcomes = list(outcomes)

        class Response:
            def __init__(self, outcome):
                self.outcome = outcome

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read(self):
                if isinstance(self.outcome, tuple):
                    raise self.outcome[1]
                return self.outcome

        def urlopen(*args, **kwargs):
            self.attempts += 1
            outcome = outcomes.pop(0)
            if isinstance(outcome, BaseException):
                raise outcome
            return Response(outcome)

        fn = fn or (lambda: self.gh._request("GET", "/repos/acme/app", "t"))
        with mock.patch.object(ps.urllib.request, "urlopen", urlopen), \
                redirect_stderr(StringIO()) as err:
            self.stderr = err
            return fn()

    def truncated(self):
        return ("read", http.client.IncompleteRead(b"{", 5))

    def http_error(self, code):
        return urllib.error.HTTPError("https://api.github.com/x", code, "msg", {},
                                      BytesIO(b'{"message": "no"}'))

    def graphql(self, query, **options):
        return lambda: self.gh._graphql(query, **options)

    def test_a_truncated_response_once_then_a_full_one_succeeds(self):
        self.assertEqual(self.call([self.truncated(), b'{"ok": 1}']), {"ok": 1})
        self.assertEqual(self.attempts, 2)
        self.assertIn("retry", self.stderr.getvalue().lower())

    def test_a_truncated_response_every_time_is_a_sync_error_after_the_last_attempt(self):
        with self.assertRaises(ps.SyncError) as raised:
            self.call([self.truncated()] * 3)
        self.assertEqual(self.attempts, 3)
        self.assertIn("IncompleteRead", str(raised.exception))
        self.assertIsNotNone(raised.exception.__cause__)

    def test_transient_statuses_and_transport_errors_are_retried(self):
        for failure in (self.http_error(502), self.http_error(503), self.http_error(504),
                        urllib.error.URLError(TimeoutError("timed out")),
                        urllib.error.URLError(ConnectionResetError("reset")),
                        TimeoutError("timed out"), ConnectionResetError("reset"),
                        ("read", http.client.RemoteDisconnected("closed"))):
            self.attempts = 0
            with self.subTest(failure=failure):
                self.assertEqual(self.call([failure, b'{"ok": 1}']), {"ok": 1})
                self.assertEqual(self.attempts, 2)

    def test_503_then_200_succeeds(self):
        self.assertEqual(self.call([self.http_error(503), b'{"ok": 2}']), {"ok": 2})

    def test_client_errors_are_not_retried(self):
        for code in (401, 403, 422):
            self.attempts = 0
            with self.subTest(code=code), self.assertRaises(ps.SyncError):
                self.call([self.http_error(code), b'{"ok": 1}'])
            self.assertEqual(self.attempts, 1)

    def test_a_name_resolution_failure_is_not_retried(self):
        with self.assertRaises(ps.SyncError):
            self.call([urllib.error.URLError("no route"), b"{}"])
        self.assertEqual(self.attempts, 1)

    def test_a_graphql_error_in_a_200_body_is_not_retried(self):
        with self.assertRaises(ps.SyncError) as raised:
            self.call([b'{"errors": [{"message": "bad"}]}', b'{"data": {}}'],
                      self.graphql("{ viewer { login } }", idempotent=True))
        self.assertEqual(self.attempts, 1)
        self.assertIn("GraphQL error", str(raised.exception))

    def test_a_graphql_query_is_retried(self):
        data = self.call([self.http_error(503), b'{"data": {"x": 1}}'],
                         self.graphql("query Q { viewer { login } }", idempotent=True))
        self.assertEqual(data, {"x": 1})
        self.assertEqual(self.attempts, 2)

    def test_a_mutation_is_never_retried(self):
        for query in ("mutation M { x }", "  mutation { x }", "# c\nmutation { x }",
                      "fragment F on T { id }\nmutation { x }", "﻿mutation { x }",
                      ",mutation { x }"):
            self.attempts = 0
            with self.subTest(query=query), self.assertRaises(ps.SyncError):
                self.call([self.http_error(503), b'{"data": {}}'], self.graphql(query))
            self.assertEqual(self.attempts, 1)

    def test_a_mutation_marked_idempotent_is_still_attempted_once(self):
        for query in ("fragment F on T { id }\nmutation { x }", "﻿mutation { x }"):
            self.attempts = 0
            with self.subTest(query=query), self.assertRaises(ps.SyncError):
                self.call([self.http_error(503), b'{"data": {}}'],
                          self.graphql(query, idempotent=True))
            self.assertEqual(self.attempts, 1)

    def test_an_unmarked_graphql_call_is_attempted_once(self):
        with self.assertRaises(ps.SyncError):
            self.call([self.http_error(503), b'{"data": {}}'],
                      self.graphql("query Q { viewer { login } }"))
        self.assertEqual(self.attempts, 1)
        self.assertEqual(self.sleeps, [])

    def test_a_truncated_mutation_response_is_not_retried(self):
        with self.assertRaises(ps.SyncError):
            self.call([self.truncated(), b'{"data": {}}'], self.graphql("mutation { x }"))
        self.assertEqual(self.attempts, 1)

    def test_a_non_get_rest_request_is_not_retried(self):
        with self.assertRaises(ps.SyncError):
            self.call([self.http_error(503), b"{}"],
                      lambda: self.gh._request("PATCH", "/repos/acme/app", "t", {"a": 1}))
        self.assertEqual(self.attempts, 1)

    def test_backoff_calls_the_injected_sleep(self):
        with self.assertRaises(ps.SyncError):
            self.call([self.http_error(503)] * 3)
        self.assertEqual(len(self.sleeps), 2)
        self.assertTrue(all(seconds > 0 for seconds in self.sleeps))
        self.assertLess(self.sleeps[0], self.sleeps[1])


class GitHubTest(unittest.TestCase):
    """Reads are batched and the board is found for a user or an organization."""

    STATUS_FIELD = {"id": "F1", "options": [{"id": f"O{i}", "name": s}
                                            for i, s in enumerate(ps.STATUSES)]}

    def github(self, answer, compare=None):
        """`compare` maps a REST compare path to its status; other REST calls fail the test."""
        gh = ps.GitHub("acme/app", "t", "p", "acme", 3)
        calls = []

        def fake_graphql(query, token=None, **variables):
            calls.append((query, token, variables))
            return answer(query, variables)

        def fake_request(method, path, token, payload=None, idempotent=None):
            calls.append((method, path, idempotent))
            return {"status": compare[path]}

        gh._graphql = fake_graphql
        if compare is not None:
            gh._request = fake_request
        return gh, calls

    def test_resolves_a_user_or_organization_project(self):
        gh, calls = self.github(lambda q, v: {"repositoryOwner": {
            "projectV2": {"id": "P1", "field": self.STATUS_FIELD}}})
        self.assertEqual(gh._project_fields()[:2], ("P1", "F1"))
        query, token, _ = calls[0]
        self.assertIn("... on User", query)
        self.assertIn("... on Organization", query)
        self.assertEqual(token, "p")

    def test_a_missing_project_or_status_field_is_an_error(self):
        for project in (None, {"id": "P1", "field": None},
                        {"id": "P1", "field": {"id": "F1", "options": [{"id": "O", "name": "Done"}]}}):
            gh, _ = self.github(lambda q, v, p=project: {"repositoryOwner": {"projectV2": p}})
            with self.assertRaises(ps.SyncError):
                gh._project_fields()

    def test_pages_are_followed(self):
        pages = {None: (["a"], "c1"), "c1": (["b"], None)}

        def answer(query, variables):
            nodes, cursor = pages[variables["cursor"]]
            return {"repository": {"refs": {
                "nodes": [{"name": n} for n in nodes],
                "pageInfo": {"hasNextPage": cursor is not None, "endCursor": cursor}}}}

        gh, calls = self.github(answer)
        self.assertEqual([n["name"] for n in gh._repository("q", "refs")], ["a", "b"])
        self.assertEqual(len(calls), 2)

    def test_sub_issues_from_other_repositories_are_skipped(self):
        def node(number, repo="acme/app", subs=None):
            found = {"number": number, "state": "OPEN", "body": "", "id": f"I_{number}",
                     "labels": {"nodes": []}, "repository": {"nameWithOwner": repo}}
            if subs is not None:
                found["body"] = f"**Sprint branch**: `{SPRINT}`"
                found["labels"] = {"nodes": [{"name": "sprint"}]}
                found["subIssues"] = {"nodes": subs}
            return found

        def answer(query, variables):
            # The milestones query also lists issues, so it is matched first.
            connection = next(c for c in ("milestones", "issues", "pullRequests", "refs",
                                          "releases") if f"{c}(" in query)
            nodes = {
                "issues": [node(80, subs=[node(5, "other/lib"), node(81)])],
                "pullRequests": [{"number": 7, "state": "MERGED", "baseRefName": SPRINT,
                                  "headRefName": "fix/invoice", "body": "Closes #81",
                                  "isDraft": False, "mergedAt": DAY1},
                                 {"number": 90, "state": "MERGED", "baseRefName": "dev",
                                  "headRefName": SPRINT, "body": "", "isDraft": False,
                                  "mergedAt": DAY1}],
                "refs": [{"name": "dev"}],  # the integration branch exists (#551)
            }.get(connection, [])
            return {"repository": {connection: {
                "nodes": nodes, "pageInfo": {"hasNextPage": False, "endCursor": None}}}}

        gh, _ = self.github(answer)
        output = StringIO()
        with redirect_stdout(output):
            snap = gh.snapshot()
        self.assertEqual(snap.sprints[0].sub_issues, (81,))
        self.assertEqual(snap.prs[1].merged_at, DAY1)
        self.assertNotIn(5, snap.tickets)
        self.assertIn("other/lib#5", output.getvalue())
        # This repository's #5 is neither moved nor closed.
        board = {("Issue", 5): ps.BoardItem("PVTI_5", "In progress")}
        self.assertEqual(ps.plan(snap, board), [ps.CloseSprint(80, 90, (81,))])

    def test_milestones_bring_their_issues(self):
        def answer(query, variables):
            connection = next(c for c in ("milestones", "issues", "pullRequests", "refs",
                                          "releases") if f"{c}(" in query)
            nodes = {"milestones": [{"number": 4, "title": "Patch (v3.6.1)", "issues": {"nodes": [
                {"number": 5, "state": "OPEN", "body": "", "id": "I_5",
                 "labels": {"nodes": [{"name": "fix"}]}}]}}],
                     "refs": [{"name": "dev"}]}.get(connection, [])
            return {"repository": {connection: {
                "nodes": nodes, "pageInfo": {"hasNextPage": False, "endCursor": None}}}}

        gh, _ = self.github(answer)
        snap = gh.snapshot()
        self.assertEqual(snap.open_milestones,
                         [{"number": 4, "title": "Patch (v3.6.1)", "issues": [5]}])
        self.assertEqual(snap.milestone_issues[5], ps.Issue(5, "OPEN", frozenset({"fix"}), "", (), "I_5"))

    def releases_answer(self, releases, tags):
        """Milestone #4 `M8 ... (v0.15.1)` with Integrated issue #5, the releases, the tags."""
        def answer(query, variables):
            if "defaultBranchRef" in query:
                return {"repository": {"defaultBranchRef": {"name": "main"}}}
            connection = next(c for c in ("milestones", "issues", "pullRequests", "refs",
                                          "releases") if f"{c}(" in query)
            nodes = {
                "milestones": [{"number": 4, "title": "M8 Relaxation test fix (v0.15.1)",
                                "issues": {"nodes": [{"number": 5, "state": "OPEN", "body": "",
                                                      "id": "I_5", "labels": {"nodes": []}}]}}],
                "pullRequests": [{"number": 7, "state": "MERGED", "baseRefName": "dev",
                                  "headRefName": "fix/x", "body": "Closes #5", "isDraft": False,
                                  "mergedAt": DAY1}],
                "releases": releases,
                # The integration branch `dev` exists (#551).
                "refs": ([{"name": tag} for tag in tags] if "refs/tags/" in query
                         else [{"name": "dev"}]),
            }.get(connection, [])
            return {"repository": {connection: {
                "nodes": nodes, "pageInfo": {"hasNextPage": False, "endCursor": None}}}}
        return answer

    # The tag is named in full, so a branch named like it is not compared instead.
    COMPARE = "/repos/acme/app/compare/main...refs/tags/v0.15.1?per_page=1"

    def test_a_version_tag_is_a_release_without_a_published_release(self):
        # A tag made before its GitHub Release (or with none, as before 0.21.0) is a release.
        for status in ("behind", "identical"):
            with self.subTest(status=status):
                gh, calls = self.github(self.releases_answer([], ["v0.15.1", "latest", "v0.15"]),
                                        {self.COMPARE: status})
                snap = gh.snapshot()
                self.assertEqual(snap.releases, frozenset({"v0.15.1"}))
                self.assertEqual(ps.plan(snap, None), [ps.CloseMilestone(
                    4, "M8 Relaxation test fix (v0.15.1)", (5,), "v0.15.1")])
                # One read per release of an open milestone, retried when transient.
                self.assertIn(("GET", self.COMPARE, True), calls)

    def test_a_tag_not_on_the_default_branch_is_not_a_release(self):
        for status in ("ahead", "diverged"):
            with self.subTest(status=status):
                gh, _ = self.github(self.releases_answer([], ["v0.15.1"]), {self.COMPARE: status})
                snap = gh.snapshot()
                self.assertEqual(snap.releases, frozenset())
                self.assertEqual(snap.unreachable, frozenset({"v0.15.1"}))
                self.assertEqual(snap.default_branch, "main")
                self.assertEqual(ps.plan(snap, None), [ps.ReleaseNotOnDefaultBranch(
                    4, "M8 Relaxation test fix (v0.15.1)", "v0.15.1", "main")])

    def test_only_releases_of_open_milestones_are_compared(self):
        gh, calls = self.github(self.releases_answer([], ["v0.15.1", "v0.14.0"]),
                                {self.COMPARE: "behind"})
        gh.snapshot()
        self.assertEqual([c[1] for c in calls if c[0] == "GET"], [self.COMPARE])

    def test_a_failed_reachability_check_is_a_sync_error(self):
        gh, _ = self.github(self.releases_answer([], ["v0.15.1"]))
        gh.sleep = lambda seconds: None
        failures = [urllib.error.HTTPError(self.COMPARE, 404, "Not Found", {}, BytesIO(b"{}")),
                    urllib.error.HTTPError(self.COMPARE, 503, "Unavailable", {}, BytesIO(b""))]
        for failure in failures:
            with self.subTest(code=failure.code), \
                    mock.patch.object(ps.urllib.request, "urlopen", side_effect=failure), \
                    redirect_stderr(StringIO()):
                with self.assertRaises(ps.SyncError) as raised:
                    gh.snapshot()
                self.assertIn("compare/main...refs/tags/v0.15.1", str(raised.exception))
        gh, _ = self.github(self.releases_answer([], ["v0.15.1"]), {self.COMPARE: None})
        with self.assertRaises(ps.SyncError):
            gh.snapshot()

    def test_published_releases_still_count_and_drafts_do_not(self):
        gh, _ = self.github(self.releases_answer(
            [{"tagName": "v0.15.1", "isDraft": False}, {"tagName": "v0.16.0", "isDraft": True}],
            []), {self.COMPARE: "behind"})
        snap = gh.snapshot()
        self.assertEqual(snap.releases, frozenset({"v0.15.1"}))
        self.assertEqual(len(ps.plan(snap, None)), 1)

    def test_a_release_on_an_already_counted_tag_changes_nothing(self):
        # template ADR 0037: a GitHub Release published for a pushed tag, including a backfilled
        # one for an old tag, counts once by its tag name and plans what the tag alone planned.
        tag_only, _ = self.github(self.releases_answer([], ["v0.15.1", "v0.14.0"]),
                                  {self.COMPARE: "behind"})
        both, calls = self.github(self.releases_answer(
            [{"tagName": "v0.15.1", "isDraft": False}, {"tagName": "v0.14.0", "isDraft": False}],
            ["v0.15.1", "v0.14.0"]), {self.COMPARE: "behind"})
        before, after = tag_only.snapshot(), both.snapshot()
        self.assertEqual(after.releases, before.releases)
        self.assertEqual(ps.plan(after, None), ps.plan(before, None))
        # The backfilled v0.14.0 names no open milestone: it is not even compared.
        self.assertEqual([c[1] for c in calls if c[0] == "GET"], [self.COMPARE])

    def test_every_request_failure_is_a_sync_error(self):
        gh = ps.GitHub("acme/app", "t")
        gh.sleep = lambda seconds: None

        class Response:
            def __init__(self, body):
                self.body = body

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read(self):
                return self.body

        failures = [urllib.error.URLError("no route"), TimeoutError("timed out"),
                    ConnectionResetError("reset"), Response(b"<html>502</html>")]
        for failure in failures:
            def urlopen(*args, failure=failure, **kwargs):
                if isinstance(failure, Response):
                    return failure
                raise failure

            with self.subTest(failure=failure), \
                    mock.patch.object(ps.urllib.request, "urlopen", urlopen), \
                    redirect_stderr(StringIO()):
                with self.assertRaises(ps.SyncError) as raised:
                    gh._request("GET", "/repos/acme/app", "t")
                self.assertIn("GET /repos/acme/app", str(raised.exception))
                self.assertIsNotNone(raised.exception.__cause__)

    def test_the_board_keeps_only_this_repositorys_items(self):
        def answer(query, variables):
            if "repositoryOwner" in query:
                return {"repositoryOwner": {"projectV2": {"id": "P1", "field": self.STATUS_FIELD}}}
            return {"node": {"items": {"pageInfo": {"hasNextPage": False, "endCursor": None},
                                       "nodes": [
                {"id": "A", "status": {"name": "Ready"},
                 "content": {"__typename": "Issue", "number": 1,
                             "repository": {"nameWithOwner": "acme/app"}}},
                {"id": "B", "status": None,
                 "content": {"__typename": "PullRequest", "number": 2,
                             "repository": {"nameWithOwner": "acme/app"}}},
                {"id": "C", "status": {"name": "Done"},
                 "content": {"__typename": "Issue", "number": 1,
                             "repository": {"nameWithOwner": "acme/other"}}},
                {"id": "D", "status": None, "content": None},
            ]}}}

        gh, _ = self.github(answer)
        self.assertEqual(gh.board(), {("Issue", 1): ps.BoardItem("A", "Ready"),
                                      ("PullRequest", 2): ps.BoardItem("B", None)})


    def listing(self, nodes):
        def answer(query, variables):
            if "repositoryOwner" in query:
                return {"repositoryOwner": {"projectV2": {"id": "P1", "field": self.STATUS_FIELD}}}
            return {"node": {"items": {"pageInfo": {"hasNextPage": False, "endCursor": None},
                                       "nodes": nodes}}}
        return self.github(answer)[0]

    @staticmethod
    def item(item_id, repo, number=1):
        return {"id": item_id, "status": None,
                "content": {"__typename": "Issue", "number": number,
                            "repository": {"nameWithOwner": repo}}}

    def test_the_board_counts_listed_readable_and_matched_items(self):
        gh = self.listing([self.item("A", "acme/app"), self.item("C", "acme/other"),
                           {"id": "D", "status": None, "content": None}])
        gh.board()
        self.assertEqual(gh.board_counts, (3, 2, 1))

    def test_a_listing_with_no_readable_content_is_an_error(self):
        gh = self.listing([{"id": "A", "status": None, "content": None},
                           {"id": "B", "status": None, "content": {}}])
        with self.assertRaises(ps.SyncError) as raised:
            gh.board()
        self.assertIn("cannot read", str(raised.exception))
        self.assertIn("2 item(s)", str(raised.exception))

    @staticmethod
    def draft(item_id):
        # A draft matches neither the Issue nor the PullRequest fragment, so its content is empty.
        return {"id": item_id, "type": "DRAFT_ISSUE", "status": None, "content": {}}

    def test_a_board_of_drafts_only_is_not_an_error(self):
        gh = self.listing([self.draft("A"), self.draft("B")])
        self.assertEqual(gh.board(), {})
        self.assertEqual(gh.board_counts, (2, 2, 0))

    def test_a_board_of_redacted_items_only_is_an_error(self):
        gh = self.listing([{"id": "A", "type": "REDACTED", "status": None, "content": None}])
        with self.assertRaises(ps.SyncError):
            gh.board()

    def test_drafts_do_not_hide_unreadable_items(self):
        gh = self.listing([self.draft("A"),
                           {"id": "B", "type": "REDACTED", "status": None, "content": None}])
        with self.assertRaises(ps.SyncError):
            gh.board()

    def test_the_board_query_selects_the_item_type(self):
        queries = []

        def answer(query, variables):
            queries.append(query)
            if "repositoryOwner" in query:
                return {"repositoryOwner": {"projectV2": {"id": "P1", "field": self.STATUS_FIELD}}}
            return {"node": {"items": {"pageInfo": {"hasNextPage": False, "endCursor": None},
                                       "nodes": []}}}
        self.github(answer)[0].board()
        self.assertRegex(queries[-1], r"nodes \{ id\s+type\b")

    def test_the_board_query_filters_active_items_by_default(self):
        variables_seen = []

        def answer(query, variables):
            variables_seen.append(variables)
            if "repositoryOwner" in query:
                return {"repositoryOwner": {"projectV2": {"id": "P1", "field": self.STATUS_FIELD}}}
            return {"node": {"items": {"pageInfo": {"hasNextPage": False, "endCursor": None},
                                       "nodes": []}}}
        gh = self.github(answer)[0]
        gh.board()
        self.assertEqual(variables_seen[-1].get("query_filter"), "-status:Done")
        gh.board(query=None)
        self.assertNotIn("query_filter", variables_seen[-1])

    def test_an_empty_board_is_not_an_error(self):
        gh = self.listing([])
        self.assertEqual(gh.board(), {})
        self.assertEqual(gh.board_counts, (0, 0, 0))

    def test_a_board_of_other_repositories_only_is_not_an_error(self):
        # The content is readable, so the listing can be trusted: this repository is new on it.
        gh = self.listing([self.item("C", "acme/other")])
        self.assertEqual(gh.board(), {})
        self.assertEqual(gh.board_counts, (1, 1, 0))


    def test_removing_a_sub_issue_uses_the_repository_token(self):
        gh, calls = self.github(lambda q, v: {"removeSubIssue": {"issue": {"number": 80}}})
        gh.remove_sub_issue("I_80", "I_82")
        query, token, variables = calls[0]
        self.assertIn("removeSubIssue", query)
        self.assertIsNone(token)  # the default: the repository token, not PROJECT_TOKEN
        self.assertEqual(variables, {"parent": "I_80", "child": "I_82"})

    def test_the_snapshot_reads_titles_parents_ids_and_head_shas(self):
        def node(number, **fields):
            return {"number": number, "state": "OPEN", "body": "", "id": f"I_{number}",
                    "labels": {"nodes": []}, **fields}

        def answer(query, variables):
            connection = next(c for c in ("milestones", "issues", "pullRequests", "refs",
                                          "releases") if f"{c}(" in query)
            nodes = {
                "milestones": [{"number": 18, "title": "M18 — Lanes (v0.25.0)", "issues": {
                    "nodes": [node(5, title="Link", databaseId=1005,
                                   parent={"number": 40,
                                           "repository": {"nameWithOwner": "acme/app"}}),
                              node(6, title="Other", databaseId=1006, parent=None)]}}],
                "pullRequests": [{"number": 7, "state": "OPEN", "baseRefName": SPRINT,
                                  "headRefName": TICKET, "body": "", "isDraft": False,
                                  "mergedAt": None, "headRefOid": "abc"}],
                "refs": [{"name": "dev"}],  # the integration branch exists (#551)
            }.get(connection, [])
            return {"repository": {connection: {
                "nodes": nodes, "pageInfo": {"hasNextPage": False, "endCursor": None}}}}

        gh, calls = self.github(answer)
        with redirect_stdout(StringIO()):
            snap = gh.snapshot()
        self.assertEqual((snap.milestone_issues[5].title, snap.milestone_issues[5].parent,
                          snap.milestone_issues[5].database_id), ("Link", "acme/app#40", 1005))
        self.assertEqual(snap.milestone_issues[6].parent, "")
        self.assertEqual(snap.prs[0].head_sha, "abc")
        self.assertTrue(all("parent {" in q for q, _, _ in calls if "issues(" in q))


# ─── One record per piece of work (#616) ─────────────────────────────────────

M18 = "M18 — Release lanes (v0.25.0)"
SPRINT36 = "feat/sprint-36-release-lanes"


def ticket(number, branch, title="", parent="", state="OPEN", labels=()):
    return ps.Issue(number, state, frozenset(labels), f"**Ticket branch**: `{branch}`\n", (),
                    f"I_{number}", title, parent, 1000 + number)


def sprint_issue(number, branch=SPRINT36, subs=(), state="OPEN", title=""):
    body = f"**Sprint branch**: `{branch}`\n" if branch else "Patch sprint\n"
    return ps.Issue(number, state, frozenset(["sprint"]), body, tuple(subs), f"I_{number}",
                    title)


def milestone_work(sprints, issues, prs=(), title=M18):
    """Open milestone #18 holding the sprint issues and `issues` (number to Issue)."""
    everything = {**{s.number: s for s in sprints}, **issues}
    tickets = {}
    for sprint in sprints:
        for number in sprint.sub_issues:
            tickets[number] = everything.get(number) or issue(number)
    return ps.Snapshot(list(sprints), tickets, list(prs), frozenset(),
                       [{"number": 18, "title": title, "issues": sorted(everything)}],
                       frozenset(), everything)


class ResolveTest(unittest.TestCase):
    """Each open PR resolves to its ticket by a fixed chain, first match wins."""

    def snap(self, *prs):
        issues = {5: ticket(5, "feat/ticket-36.2-sync"), 6: ticket(6, "fix/ticket-36.3-other")}
        return milestone_work([sprint_issue(40, subs=(5, 6))], issues, prs)

    def test_a_closing_keyword_or_refs_comes_first(self):
        snap = self.snap()
        for body in ("Closes #6", "Refs #6", "Fixes #6\nRefs #5"):
            with self.subTest(body=body):
                found = pr(7, "OPEN", SPRINT36, "feat/ticket-36.2-sync", body)
                self.assertEqual(ps.resolve_pr(found, snap), 6)

    def test_the_branch_line_comes_second(self):
        found = pr(7, "OPEN", SPRINT36, "feat/ticket-36.2-sync", "No reference")
        self.assertEqual(ps.resolve_pr(found, self.snap()), 5)

    def test_an_earlier_pr_with_the_same_head_sha_comes_third(self):
        earlier = ps.PullRequest(3, "CLOSED", SPRINT36, "old/name", "Closes #6", head_sha="abc")
        later = ps.PullRequest(9, "OPEN", SPRINT36, "new/name", "", head_sha="abc")
        self.assertEqual(ps.resolve_pr(later, self.snap(earlier, later)), 6)
        # A later PR with the same head is not an earlier one.
        self.assertIsNone(ps.resolve_pr(
            ps.PullRequest(3, "OPEN", SPRINT36, "old/name", "", head_sha="abc"),
            self.snap(ps.PullRequest(9, "CLOSED", SPRINT36, "x/y", "Closes #6",
                                     head_sha="abc"))))

    def test_a_replaces_line_names_the_earlier_pr(self):
        earlier = pr(3, "CLOSED", SPRINT36, "old/name", "Closes #6")
        later = pr(9, "OPEN", SPRINT36, "new/name", "Replaces #3")
        self.assertEqual(ps.resolve_pr(later, self.snap(earlier, later)), 6)

    def test_a_chain_of_replacements_and_a_cycle_end(self):
        first = pr(2, "CLOSED", SPRINT36, "a/one", "Closes #5")
        second = pr(3, "CLOSED", SPRINT36, "a/two", "Replaces #2")
        third = pr(4, "OPEN", SPRINT36, "a/three", "Replaces #3")
        self.assertEqual(ps.resolve_pr(third, self.snap(first, second, third)), 5)
        loop_a = pr(2, "CLOSED", SPRINT36, "a/one", "Replaces #3")
        loop_b = pr(3, "OPEN", SPRINT36, "a/two", "Replaces #2")
        self.assertIsNone(ps.resolve_pr(loop_b, self.snap(loop_a, loop_b)))

    def test_an_unmatched_pr_resolves_to_nothing(self):
        self.assertIsNone(ps.resolve_pr(pr(7, "OPEN", SPRINT36, "x/y", ""), self.snap()))

    def test_a_replacing_pr_carries_the_ticket_status(self):
        earlier = pr(3, "CLOSED", SPRINT36, "old/name", "Closes #6")
        snap = self.snap(earlier, pr(9, "OPEN", SPRINT36, "new/name", "Replaces #3"))
        self.assertEqual(ps.ticket_status(snap.tickets[6], snap), "In review")
        snap = self.snap(earlier, pr(9, "MERGED", SPRINT36, "new/name", "Replaces #3"))
        self.assertEqual(ps.ticket_status(snap.tickets[6], snap), "Integrated")

    def test_a_replaced_partial_pr_stays_partial(self):
        earlier = pr(3, "CLOSED", SPRINT36, "old/name", "Refs #6")
        snap = self.snap(earlier, pr(9, "MERGED", SPRINT36, "new/name", "Replaces #3"))
        self.assertEqual(ps.ticket_status(snap.tickets[6], snap), "In progress")


class AutoParentTest(unittest.TestCase):
    """A ticket in an open milestone with no parent goes under its milestone's single sprint."""

    def test_a_ticket_without_a_parent_is_linked_under_the_single_sprint(self):
        snap = milestone_work([sprint_issue(40)], {5: ticket(5, "feat/ticket-36.2-sync")})
        self.assertEqual(ps.plan(snap), [ps.LinkTicket(5, 40, M18, 1005)])

    def test_the_linked_ticket_follows_the_ticket_rules_in_the_same_run(self):
        snap = milestone_work([sprint_issue(40)], {5: ticket(5, "feat/ticket-36.2-sync")})
        board = {("Issue", 40): ps.BoardItem("PVTI_40", "Backlog"),
                 ("Issue", 5): ps.BoardItem("PVTI_5", "Backlog")}
        actions = ps.plan(snap, board)
        self.assertEqual(actions[0], ps.LinkTicket(5, 40, M18, 1005))
        self.assertIn(ps.SetStatus(5, "Ready", "Backlog", "PVTI_5", "I_5"), actions)
        self.assertIn(ps.SetStatus(40, "Ready", "Backlog", "PVTI_40", "I_40"), actions)

    def test_a_second_run_changes_nothing(self):
        linked = milestone_work([sprint_issue(40, subs=(5,))],
                                {5: ticket(5, "feat/ticket-36.2-sync", parent="acme/app#40")})
        self.assertEqual(ps.plan(linked), [])

    def test_two_open_sprints_are_named_and_nothing_is_linked(self):
        snap = milestone_work([sprint_issue(40), sprint_issue(41, "feat/sprint-36-more")],
                              {5: ticket(5, "feat/ticket-36.2-sync")})
        self.assertEqual(ps.plan(snap), [ps.ParentUnclear(5, M18, (40, 41))])

    def test_the_one_open_sprint_its_branch_fits_takes_it(self):
        # #1124: a milestone with several open sprints still links a ticket that fits only one.
        # #636 review: a ticket returned to the backlog fits none and is left alone.
        sprints = [sprint_issue(40), sprint_issue(41, "feat/sprint-37-next")]
        snap = milestone_work(sprints, {5: ticket(5, "feat/ticket-36.2-sync"),
                                        6: ticket(6, "feat/ticket-35.4-old")})
        self.assertEqual([a for a in ps.plan(snap)
                          if isinstance(a, (ps.LinkTicket, ps.ParentUnclear))],
                         [ps.LinkTicket(5, 40, M18, 1005)])

    def test_two_fitting_sprints_among_others_are_named_and_nothing_is_linked(self):
        sprints = [sprint_issue(40), sprint_issue(41, "feat/sprint-36-more"),
                   sprint_issue(42, "feat/sprint-37-next")]
        snap = milestone_work(sprints, {5: ticket(5, "feat/ticket-36.2-sync")})
        self.assertEqual(ps.plan(snap), [ps.ParentUnclear(5, M18, (40, 41))])

    def test_the_unclear_parent_line_does_not_ask_to_relink_a_backlog_ticket(self):
        with redirect_stdout(StringIO()):
            [line] = ps.execute([ps.ParentUnclear(5, M18, (40, 41))], FakeGitHub(),
                                apply=True, close_merged=True)
        self.assertNotIn("by hand", line)
        self.assertIn("template ADR 0017", line)

    def test_a_patch_sprint_takes_a_patch_ticket(self):
        snap = milestone_work([sprint_issue(40, branch=None)], {5: ticket(5, "fix/login-crash")})
        self.assertEqual(ps.plan(snap), [ps.LinkTicket(5, 40, M18, 1005)])

    def test_the_sprint_changelog_issue_is_linked_by_its_sprint_number(self):
        snap = milestone_work([sprint_issue(40)], {5: ticket(5, "docs/sprint-36-changelog")})
        self.assertEqual(ps.plan(snap), [ps.LinkTicket(5, 40, M18, 1005)])

    def test_tickets_that_do_not_belong_to_the_single_sprint_are_left_alone(self):
        cases = {
            # Returned to the backlog when an earlier sprint closed (template ADR 0017).
            "another sprint's number": (sprint_issue(40), ticket(5, "feat/ticket-35.4-old")),
            "a patch branch under a numbered sprint": (sprint_issue(40), ticket(5, "fix/x")),
            "a numbered ticket under a patch sprint": (sprint_issue(40, branch=None),
                                                       ticket(5, "feat/ticket-35.4-old")),
            # Linked by hand once its sprint is closed (`agile-workflow` Section 7).
            "the release issue": (sprint_issue(40), ticket(5, "chore/release-0.25.0")),
            "a parent elsewhere": (sprint_issue(40),
                                   ticket(5, "feat/ticket-36.2-x", parent="acme/app#3")),
            "awaiting approval": (sprint_issue(40),
                                  ticket(5, "feat/ticket-36.2-x", labels=["proposed"])),
            "closed": (sprint_issue(40), ticket(5, "feat/ticket-36.2-x", state="CLOSED")),
            "a closed sprint": (sprint_issue(40, state="CLOSED"),
                                ticket(5, "feat/ticket-36.2-x")),
            "no branch line": (sprint_issue(40), issue(5)),
        }
        for name, (sprint, work) in cases.items():
            with self.subTest(name):
                snap = milestone_work([sprint], {5: work})
                self.assertEqual([a for a in ps.plan(snap)
                                  if isinstance(a, (ps.LinkTicket, ps.ParentUnclear))], [])

    def test_only_a_sprint_of_the_same_milestone_is_a_candidate(self):
        snap = milestone_work([sprint_issue(40)], {5: ticket(5, "feat/ticket-36.2-sync")})
        snap.open_milestones = [{"number": 18, "title": M18, "issues": [5]},
                                {"number": 19, "title": "M19 — Next (v0.26.0)", "issues": [40]}]
        self.assertEqual(ps.plan(snap), [])

    def test_a_dry_run_prints_the_link_and_writes_nothing(self):
        gh = FakeGitHub()
        with redirect_stdout(StringIO()):
            lines = ps.execute([ps.LinkTicket(5, 40, M18, 1005)], gh, apply=False,
                               close_merged=False)
        self.assertEqual(gh.writes, [])
        self.assertEqual(lines[0], f"#5: link under sprint #40 (milestone {M18!r})")
        self.assertEqual(shlex.split(lines[1]), [
            "gh", "api", "-X", "POST", "repos/{owner}/{repo}/issues/40/sub_issues",
            "-F", "sub_issue_id=1005"])

    def test_apply_links_and_prints_each_link(self):
        gh = FakeGitHub()
        with redirect_stdout(StringIO()):
            lines = ps.execute([ps.LinkTicket(5, 40, M18, 1005)], gh, apply=True,
                               close_merged=False)
        self.assertEqual(gh.writes, [("link", 40, 1005)])
        self.assertEqual(lines, [f"#5: linked under sprint #40 (milestone {M18!r})"])

    def test_an_unclear_parent_is_named_and_writes_nothing(self):
        gh = FakeGitHub()
        with redirect_stdout(StringIO()):
            lines = ps.execute([ps.ParentUnclear(5, M18, (40, 41))], gh, apply=True,
                               close_merged=True)
        self.assertEqual(gh.writes, [])
        self.assertIn("#40, #41", lines[0])
        self.assertIn("not linked", lines[0])

    def test_the_link_uses_the_sub_issue_api(self):
        gh = ps.GitHub("acme/app", "t")
        calls = []
        gh._request = lambda *args, **kwargs: calls.append((args, kwargs))
        gh.add_sub_issue(40, 1005)
        self.assertEqual(calls, [(("POST", "/repos/acme/app/issues/40/sub_issues", "t",
                                   {"sub_issue_id": 1005}), {})])


class DuplicatesTest(unittest.TestCase):
    """Every run lists duplicate candidates and creates nothing."""

    def test_two_open_tickets_with_one_branch_line(self):
        snap = milestone_work([sprint_issue(40, subs=(5,))],
                              {5: ticket(5, "feat/ticket-36.2-a"),
                               6: ticket(6, "feat/ticket-36.2-a", parent="acme/app#2"),
                               7: ticket(7, "feat/ticket-36.2-a", state="CLOSED")})
        self.assertEqual(ps.duplicates(snap),
                         ["Open tickets #5, #6 name the same branch `feat/ticket-36.2-a`."])

    def test_two_open_prs_from_one_branch(self):
        snap = milestone_work([sprint_issue(40, subs=(5,))], {5: ticket(5, "feat/ticket-36.2-a")},
                              [pr(7, "OPEN", SPRINT36, "feat/ticket-36.2-a"),
                               pr(8, "OPEN", "dev", "feat/ticket-36.2-a"),
                               pr(9, "CLOSED", SPRINT36, "feat/ticket-36.2-a"),
                               # Long-lived heads open several PRs by design.
                               pr(10, "OPEN", "main", "dev"), pr(11, "OPEN", SPRINT36, "dev")])
        self.assertEqual(ps.duplicates(snap), [
            "Open PRs #7, #8 come from the same branch `feat/ticket-36.2-a` (ticket #5)."])

    def test_equal_normalised_titles_in_one_milestone(self):
        snap = milestone_work([sprint_issue(40, title="feat(sync): auto-link tickets")], {
            5: ticket(5, "feat/ticket-36.2-a", "feat(governance): Auto-link tickets!"),
            6: ticket(6, "feat/ticket-36.5-b", "auto-link   tickets"),
            7: ticket(7, "feat/ticket-36.6-c", "Something else"),
            8: ticket(8, "feat/ticket-36.7-d", "Auto-link tickets", state="CLOSED")})
        self.assertEqual(ps.duplicates(snap), [
            f"Milestone {M18!r}: tickets #5, #6 have the same title 'auto link tickets'."])

    def test_fork_prs_from_same_named_branches_are_not_duplicates(self):
        # #636 review: two forks' `patch-1` are two heads; one repository's are one head.
        def fork(number, repo):
            return ps.PullRequest(number, "OPEN", "dev", "patch-1", head_repo=repo)

        snap = milestone_work([sprint_issue(40)], {},
                              [fork(7, "alice/app"), fork(8, "bob/app")])
        snap.repo = "acme/app"
        self.assertEqual(ps.duplicates(snap), [])
        snap.prs.append(fork(9, "alice/app"))
        self.assertEqual(ps.duplicates(snap), [
            "Open PRs #7, #9 come from the same branch `alice/app:patch-1`."])

    def test_equal_titles_count_only_tickets(self):
        # #636 review: backlog issues without a branch line are not tickets.
        snap = milestone_work([sprint_issue(40)], {
            5: ps.Issue(5, "OPEN", frozenset(), "", (), "I_5", "Flaky test"),
            6: ps.Issue(6, "OPEN", frozenset(), "", (), "I_6", "flaky test")})
        self.assertEqual(ps.duplicates(snap), [])

    def test_no_candidate_reports_nothing(self):
        snap = milestone_work([sprint_issue(40, subs=(5,))], {5: ticket(5, "feat/ticket-36.2-a")},
                              [pr(7, "OPEN", SPRINT36, "feat/ticket-36.2-a")])
        self.assertEqual(ps.duplicates(snap), [])

    def test_the_run_prints_a_duplicates_section_and_creates_nothing(self):
        def with_duplicates(fake):
            return milestone_work([sprint_issue(40, subs=(5, 6))],
                                  {5: ticket(5, "feat/ticket-36.2-a"),
                                   6: ticket(6, "feat/ticket-36.2-a")})

        with mock.patch.object(FakeRepository, "snapshot", with_duplicates):
            code, writes, output = MainTest.run_main(
                self, ["--apply"],
                {"GITHUB_ACTIONS": "true", "GITHUB_REPOSITORY": "acme/app", "GITHUB_TOKEN": "t"})
        self.assertEqual(code, 0, output)
        self.assertEqual(writes, [])
        self.assertIn("Duplicates:\n", output)
        self.assertIn("::warning::Open tickets #5, #6 name the same branch", output)


class IntegrationBranchTest(unittest.TestCase):
    """A sprint PR merged into the configured integration branch closes the sprint, whatever
    that branch is called, and a repository without it uses its default branch (#551)."""

    UNWORKED = ps.MoveToBacklog(82, 80, "no merged PR closes it", "I_82", "I_80")

    def plan(self, base, *prs, board=None, **extra):
        return ps.plan(snapshot([pr(90, "MERGED", base, SPRINT), *prs], **extra), board)

    def test_a_sprint_merged_into_a_configured_branch_closes_with_its_resolved_tickets(self):
        actions = self.plan("develop", *RESOLVED, integration_branch="develop")
        self.assertEqual(actions, [ps.CloseSprint(80, 90, (81, 82), branch="develop")])

    def test_an_unresolved_ticket_still_moves_to_the_backlog(self):
        actions = self.plan("develop", pr(7, "MERGED", SPRINT, TICKET),
                            integration_branch="develop")
        self.assertEqual(actions, [self.UNWORKED,
                                   ps.CloseSprint(80, 90, (81,), branch="develop")])

    def test_the_default_integration_branch_is_dev(self):
        self.assertEqual(snapshot().integration_branch, "dev")
        self.assertEqual(self.plan("dev", *RESOLVED), [ps.CloseSprint(80, 90, (81, 82))])

    def test_a_merge_into_dev_closes_nothing_when_another_branch_is_configured(self):
        actions = self.plan("dev", *RESOLVED, integration_branch="develop")
        self.assertEqual(actions, [ps.SprintMergedElsewhere(80, 90, "dev", "develop")])

    def test_a_ticket_pr_into_the_integration_branch_resolves_its_ticket(self):
        actions = self.plan("trunk", pr(7, "MERGED", SPRINT, TICKET),
                            pr(8, "MERGED", "trunk", "fix/late", "Closes #82"),
                            integration_branch="trunk")
        self.assertEqual(actions, [ps.CloseSprint(80, 90, (81, 82), branch="trunk")])

    def test_sprints_merged_into_the_default_branch_close_without_dev(self):
        # One long-lived branch: the sprint PR into `main` integrates and releases.
        actions = self.plan("main", pr(7, "MERGED", SPRINT, TICKET),
                            integration_branch="main", default_branch="main")
        self.assertEqual(actions, [self.UNWORKED,
                                   ps.CloseSprint(80, 90, (81,), branch="main")])

    def test_a_catch_up_pr_from_the_integration_branch_is_no_ticket_pr(self):
        catch_up = pr(9, "MERGED", SPRINT, "main", "Closes #82")
        self.assertFalse(ps.ticket_pr(catch_up, "main"))
        self.assertTrue(ps.ticket_pr(catch_up))  # with `dev`, `main` is any other head

    def test_the_close_comment_and_output_name_the_branch(self):
        self.assertEqual(ps.close_comment(90, branch="main"),
                         "Completed: sprint PR #90 was merged into `main`.")
        self.assertEqual(ps.close_comment(90), "Completed: sprint PR #90 was merged into `dev`.")
        gh = FakeGitHub()
        with redirect_stdout(StringIO()):
            lines = ps.execute([ps.CloseSprint(80, 90, (81,), branch="main")], gh, True, True)
        self.assertEqual(lines, ["Sprint #80: PR #90 merged into `main`; close #81, #80"])
        self.assertEqual(gh.writes, [("close", 81, ps.close_comment(90, branch="main")),
                                     ("close", 80, ps.close_comment(90, branch="main"))])


class SprintMergedElsewhereTest(unittest.TestCase):
    """A sprint PR merged into a branch the sync does not integrate is reported, and the sprint
    keeps its status instead of moving back to Ready once its branch is deleted (#551)."""

    BOARD = {("Issue", 80): ps.BoardItem("PVTI_n80", "In progress"),
             ("Issue", 81): ps.BoardItem("PVTI_n81", "Integrated"),
             ("Issue", 82): ps.BoardItem("PVTI_n82", "Integrated")}

    def test_the_sprint_is_reported_and_not_moved_back_to_ready(self):
        snap = snapshot([pr(90, "MERGED", "main", SPRINT), *RESOLVED])
        actions = ps.plan(snap, self.BOARD)
        self.assertEqual(actions, [ps.SprintMergedElsewhere(80, 90, "main", "dev")])
        gh = FakeGitHub()
        with redirect_stdout(StringIO()):
            lines = ps.execute(actions, gh, True, True)
        self.assertEqual(gh.writes, [])
        self.assertEqual(len(lines), 1)
        self.assertIn("Sprint #80: not closed: PR #90 merged into `main`", lines[0])
        self.assertIn("integration branch `dev`", lines[0])
        self.assertIn("integration_branch", lines[0])
        self.assertNotIn("Ready", lines[0])

    def test_a_merge_into_a_prototype_branch_is_not_reported(self):
        snap = snapshot([pr(90, "MERGED", "proto/demo", SPRINT)])
        self.assertFalse([a for a in ps.plan(snap, None)
                          if isinstance(a, ps.SprintMergedElsewhere)])

    def test_a_merge_into_the_integration_branch_wins_over_another(self):
        snap = snapshot([pr(89, "MERGED", "main", SPRINT), pr(90, "MERGED", "dev", SPRINT)])
        self.assertEqual(ps.plan(snap, None)[-1], ps.CloseSprint(80, 90, ()))

    def test_an_open_sprint_pr_keeps_its_status(self):
        snap = snapshot([pr(89, "MERGED", "main", SPRINT), pr(90, "OPEN", "dev", SPRINT)])
        board = {("Issue", 80): ps.BoardItem("PVTI_n80", "Ready")}
        self.assertIn(ps.SetStatus(80, "In review", "Ready", "PVTI_n80", "I_80"),
                      ps.plan(snap, board))


class OneBranchReleaseTest(unittest.TestCase):
    """With the integration branch the default branch, the sprint PR is also the release PR: it
    completes the release issue it names, and the milestone still waits for the tag (#551)."""

    BODY = f"**Ticket branch**: `{RELEASE_BRANCH}`"

    def released(self, base="main", integration="main", **extra):
        sprint_prs = (pr(90, "MERGED", base, SPRINT, "Refs #83", merged_at=DAY2),)
        return release_snapshot(sprint_prs=sprint_prs, release_body=self.BODY,
                                default_branch="main", integration_branch=integration, **extra)

    def test_the_sprint_pr_into_the_default_branch_completes_the_release_issue(self):
        self.assertEqual(ps.plan(self.released(), None),
                         [ps.CloseMilestone(4, M6, (83,), "v3.7.0")])

    def test_the_milestone_waits_for_the_tag_on_the_default_branch(self):
        snap = self.released(releases=(), unreachable=frozenset({"v3.7.0"}))
        self.assertEqual(ps.plan(snap, None),
                         [ps.ReleaseNotOnDefaultBranch(4, M6, "v3.7.0", "main")])

    def test_with_dev_a_sprint_pr_into_dev_completes_no_release_issue(self):
        actions = ps.plan(self.released(base="dev", integration="dev"), None)
        self.assertIsInstance(actions[0], ps.KeepMilestoneOpen)
        self.assertIn("#83", actions[0].reason)


class DevIsDefaultTest(unittest.TestCase):
    """One-branch mode means the integration branch is the default branch, whatever its name: a
    repository whose default branch is `dev` behaves as one whose default is `main` (#551)."""

    def test_a_sprint_pr_into_a_default_dev_completes_the_release_issue(self):
        sprint_prs = (pr(90, "MERGED", "dev", SPRINT, "Refs #83", merged_at=DAY2),)
        snap = release_snapshot(sprint_prs=sprint_prs, release_body=OneBranchReleaseTest.BODY,
                                default_branch="dev", integration_branch="dev")
        self.assertEqual(ps.plan(snap, None), [ps.CloseMilestone(4, M6, (83,), "v3.7.0")])

    def test_only_a_sprint_head_counts_in_one_branch_mode(self):
        sprint_prs = (pr(90, "MERGED", "dev", RELEASE_BRANCH, "Refs #83", merged_at=DAY2),)
        snap = release_snapshot(sprint_prs=sprint_prs, release_body=OneBranchReleaseTest.BODY,
                                default_branch="dev", integration_branch="dev")
        self.assertEqual(ps.shipped_by_release(snap), set())


class IntegrationBranchConfigTest(unittest.TestCase):
    """`integration_branch` in `.agents/config.json`, `dev` when absent (#551)."""

    def config(self, content):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as handle:
            handle.write(content if isinstance(content, str) else json.dumps(content))
        self.addCleanup(os.unlink, handle.name)
        return handle.name

    def test_reads_the_configured_branch(self):
        self.assertEqual(ps.integration_branch(self.config({"integration_branch": "main"})),
                         "main")
        self.assertEqual(ps.integration_branch(self.config(
            {"integration_branch": "release/next"})), "release/next")

    def test_absent_key_or_file_means_unset(self):
        self.assertIsNone(ps.integration_branch(self.config({"github_project_number": 3})))
        missing = os.path.join(tempfile.gettempdir(), "no-such-dir-551", "config.json")
        self.assertIsNone(ps.integration_branch(missing))

    def test_a_null_or_empty_key_means_unset(self):
        for value in (None, ""):
            with self.subTest(value=value):
                self.assertIsNone(ps.integration_branch(self.config({"integration_branch": value})))

    def test_a_trailing_newline_is_not_a_branch_name(self):
        for value in ("dev\n", "\ndev", "dev\r\n"):
            with self.subTest(value=value):
                with self.assertRaises(ps.SyncError):
                    ps.integration_branch(self.config({"integration_branch": value}))

    def test_an_invalid_value_is_an_error(self):
        for value in (" dev", "a b", "dev..x", "-dev", "feat/*", 3, ["dev"], "dev/",
                      "it's"):
            with self.subTest(value=value):
                with self.assertRaises(ps.SyncError):
                    ps.integration_branch(self.config({"integration_branch": value}))
        with self.assertRaises(ps.SyncError):
            ps.integration_branch(self.config("{not json"))

    def test_only_an_absent_key_without_dev_falls_back_to_the_default_branch(self):
        self.assertFalse(ps.needs_default_branch(None, frozenset({"main", "dev"})))
        self.assertTrue(ps.needs_default_branch(None, frozenset({"main"})))
        self.assertFalse(ps.needs_default_branch("main", frozenset({"main"})))

    def test_a_configured_branch_that_does_not_exist_is_an_error(self):
        with self.assertRaises(ps.SyncError) as caught:
            ps.needs_default_branch("devlop", frozenset({"main", "dev"}))
        self.assertIn("integration_branch", str(caught.exception))
        self.assertIn("devlop", str(caught.exception))

    def test_the_snapshot_reads_the_default_branch_only_without_the_configured_one(self):
        def answer(heads):
            def reply(query, variables):
                if "defaultBranchRef" in query:
                    return {"repository": {"defaultBranchRef": {"name": "main"}}}
                connection = next(c for c in ("milestones", "issues", "pullRequests", "refs",
                                              "releases") if f"{c}(" in query)
                nodes = []
                if connection == "refs" and "refs/heads/" in query:
                    nodes = [{"name": name} for name in heads]
                return {"repository": {connection: {
                    "nodes": nodes, "pageInfo": {"hasNextPage": False, "endCursor": None}}}}
            return reply

        for configured, heads, expected, reads in (
                (None, ["main", "dev"], "dev", 0), (None, ["main"], "main", 1),
                ("main", ["main", "dev"], "main", 0), ("dev", ["main", "dev"], "dev", 0)):
            with self.subTest(configured=configured, heads=heads):
                gh, calls = GitHubTest.github(self, answer(heads))
                if configured:
                    gh.integration = configured
                output = StringIO()
                with redirect_stdout(output):
                    snap = gh.snapshot()
                self.assertEqual(snap.integration_branch, expected)
                self.assertEqual(sum("defaultBranchRef" in str(c[0]) for c in calls), reads)
                if reads:
                    self.assertEqual(snap.default_branch, "main")
                    self.assertIn("`dev` does not exist", output.getvalue())

    def snapshot_from(self, config, heads):
        """The snapshot of a repository with branches `heads` and default branch `main`, its
        integration branch read from a config file holding `config`, as main() reads it."""
        def reply(query, variables):
            if "defaultBranchRef" in query:
                return {"repository": {"defaultBranchRef": {"name": "main"}}}
            connection = next(c for c in ("milestones", "issues", "pullRequests", "refs",
                                          "releases") if f"{c}(" in query)
            nodes = [{"name": name} for name in heads] \
                if connection == "refs" and "refs/heads/" in query else []
            return {"repository": {connection: {
                "nodes": nodes, "pageInfo": {"hasNextPage": False, "endCursor": None}}}}

        gh, _ = GitHubTest.github(self, reply)
        gh.integration = ps.integration_branch(self.config(config))
        with redirect_stdout(StringIO()):
            return gh.snapshot()

    def test_an_absent_key_falls_back_to_the_default_branch_without_dev(self):
        # #651: pinned apart from a stored null, so each case fails on its own.
        config = '{"github_project_number": 3}'
        self.assertEqual(self.snapshot_from(config, ["main"]).integration_branch, "main")
        self.assertEqual(self.snapshot_from(config, ["main", "dev"]).integration_branch, "dev")

    def test_a_null_key_falls_back_to_the_default_branch_without_dev(self):
        # #651: the value an update stores when the maintainer names no branch.
        config = '{"github_project_number": 3, "integration_branch": null}'
        self.assertEqual(self.snapshot_from(config, ["main"]).integration_branch, "main")
        self.assertEqual(self.snapshot_from(config, ["main", "dev"]).integration_branch, "dev")

    def test_a_mistyped_value_stops_the_run(self):
        # #651: a value of the wrong type is never read as unset.
        for value in ("false", "0", "[]", "{}", '"dev main"', '"Dev "'):
            with self.subTest(value=value):
                with self.assertRaises(ps.SyncError) as caught:
                    self.snapshot_from(f'{{"integration_branch": {value}}}', ["main"])
                self.assertIn("integration_branch", str(caught.exception))

    def test_the_snapshot_stops_for_a_configured_branch_that_does_not_exist(self):
        def reply(query, variables):
            self.assertNotIn("defaultBranchRef", query)
            connection = next(c for c in ("milestones", "issues", "pullRequests", "refs",
                                          "releases") if f"{c}(" in query)
            nodes = [{"name": "main"}, {"name": "dev"}] \
                if connection == "refs" and "refs/heads/" in query else []
            return {"repository": {connection: {
                "nodes": nodes, "pageInfo": {"hasNextPage": False, "endCursor": None}}}}

        gh, _ = GitHubTest.github(self, reply)
        gh.integration = "devlop"
        with self.assertRaises(ps.SyncError) as caught:
            gh.snapshot()
        self.assertIn("integration_branch", str(caught.exception))
        self.assertIn("devlop", str(caught.exception))

    def test_main_passes_the_configured_branch_to_the_repository(self):
        with mock.patch.object(ps, "integration_branch", return_value="trunk"):
            code, _, output = MainTest.run_main(
                self, ["--apply", "--close-merged"],
                {"GITHUB_ACTIONS": "true", "GITHUB_REPOSITORY": "acme/app", "GITHUB_TOKEN": "t"})
        self.assertEqual(code, 0, output)
        self.assertEqual(self.github_kwargs, [{"integration": "trunk"}])


# ─── Orphan PR adoption and the card's PR field (#619) ───────────────────────

MARKER = "<!-- project-sync: adopted-pr acme/app#70 -->"


def orphan(number=70, head="fix-typo", milestone=18, title="Fix a typo", state="OPEN",
           base="dev", body="", **extra):
    extra.setdefault("head_repo", "acme/app")
    return ps.PullRequest(number, state, base, head, body, title=title, milestone=milestone,
                          **extra)


def adoption_work(*prs, sprints=None, issues=None):
    snap = milestone_work(sprints or [sprint_issue(40)], issues or {}, prs)
    snap.repo = "acme/app"
    return snap


def adoptions(actions):
    return [a for a in actions if isinstance(a, (ps.AdoptPullRequest, ps.OrphanPullRequest))]


class OrphanPullRequestTest(unittest.TestCase):
    """A PR with a milestone that resolves to no record gets one ticket, behind a switch."""

    def test_with_the_switch_on_the_orphan_is_adopted_under_the_single_sprint(self):
        actions = ps.plan(adoption_work(orphan()), adopt=True)
        self.assertEqual(adoptions(actions), [
            ps.AdoptPullRequest(70, "Fix a typo", "fix-typo", 18, M18, 40, "acme/app")])

    def test_with_the_switch_off_the_orphan_is_reported_and_nothing_is_planned(self):
        [action] = adoptions(ps.plan(adoption_work(orphan())))
        self.assertIsInstance(action, ps.OrphanPullRequest)
        gh = FakeGitHub()
        with redirect_stdout(StringIO()):
            [line] = ps.execute([action], gh, apply=True, close_merged=True)
        self.assertEqual(gh.writes, [])
        self.assertIn("PR #70", line)
        self.assertIn("project_sync_adopt_orphan_prs", line)

    def test_the_marker_is_named_after_the_repository_and_the_pr(self):
        self.assertEqual(ps.adoption_marker("acme/app", 70), MARKER)

    def test_a_second_run_finds_the_ticket_and_plans_nothing(self):
        adopted = ps.Issue(90, "OPEN", frozenset(), f"{MARKER}\n**Ticket branch**: `fix-typo`\n",
                           (), "I_90", "Fix a typo", "acme/app#40", 1090)
        snap = adoption_work(orphan(), sprints=[sprint_issue(40, subs=(90,))],
                             issues={90: adopted})
        self.assertEqual(adoptions(ps.plan(snap, adopt=True)), [])

    def test_the_marker_alone_finds_the_ticket(self):
        # Its branch line was edited by hand: the marker still names the PR.
        adopted = ps.Issue(90, "OPEN", frozenset(), f"{MARKER}\n", (), "I_90", "Fix a typo")
        snap = adoption_work(orphan(), issues={90: adopted})
        self.assertEqual(adoptions(ps.plan(snap, adopt=True)), [])

    def test_a_pr_that_replaces_another_is_never_adopted_and_the_ticket_continues(self):
        earlier = ps.replace(orphan(69, head="old/name", body="Closes #5", state="CLOSED"),
                             head_sha="abc")
        for later in (orphan(70, head="new/name", body="Replaces #69"),
                      ps.replace(orphan(70, head="new/name"), head_sha="abc")):
            with self.subTest(later=later):
                snap = adoption_work(earlier, later, sprints=[sprint_issue(40, subs=(5,))],
                                     issues={5: ticket(5, "feat/ticket-36.2-sync")})
                self.assertEqual(adoptions(ps.plan(snap, adopt=True)), [])
                self.assertEqual(ps.ticket_status(snap.tickets[5], snap), "In review")

    def test_a_replacing_pr_without_a_ticket_is_reported_not_adopted(self):
        earlier = orphan(69, head="old/name", state="CLOSED")
        snap = adoption_work(earlier, orphan(70, head="new/name", body="Replaces #69"))
        [action] = adoptions(ps.plan(snap, adopt=True))
        self.assertIsInstance(action, ps.OrphanPullRequest)
        self.assertIn("#69", action.reason)

    def test_prs_that_are_not_orphans_are_left_alone(self):
        cases = {
            "names an issue": orphan(body="Refs #40"),
            "no milestone": orphan(milestone=None),
            "a closed milestone": orphan(milestone=17),
            "merged": orphan(state="MERGED"),
            "closed": orphan(state="CLOSED"),
            "a sprint PR": orphan(head=SPRINT36),
            "a release PR": orphan(head="dev", base="main"),
            "on a ticket's branch": orphan(head="feat/ticket-36.2-sync"),
        }
        for name, found in cases.items():
            with self.subTest(name):
                snap = adoption_work(found, issues={5: ticket(5, "feat/ticket-36.2-sync")})
                self.assertEqual(adoptions(ps.plan(snap, adopt=True)), [])

    def test_a_fork_pr_or_an_unclear_sprint_is_reported_not_adopted(self):
        cases = {
            "a fork": (orphan(head_repo="alice/app"), [sprint_issue(40)]),
            "a deleted fork": (orphan(head_repo=""), [sprint_issue(40)]),
            "two open sprints": (orphan(), [sprint_issue(40), sprint_issue(41)]),
            "no open sprint": (orphan(), [sprint_issue(40, state="CLOSED")]),
        }
        for name, (found, sprints) in cases.items():
            with self.subTest(name):
                [action] = adoptions(ps.plan(adoption_work(found, sprints=sprints),
                                             adopt=True))
                self.assertIsInstance(action, ps.OrphanPullRequest)

    ACTION = ps.AdoptPullRequest(70, "Fix a typo", "fix-typo", 18, M18, 40, "acme/app")

    def test_apply_creates_one_ticket_links_it_and_names_it_on_the_pr(self):
        gh = FakeGitHub()
        with redirect_stdout(StringIO()):
            lines = ps.execute([self.ACTION], gh, apply=True, close_merged=False)
        [create, link, comment] = gh.writes
        self.assertEqual(create[:2], ("create", "Fix a typo"))
        self.assertIn(MARKER, create[2])
        self.assertIn("**Ticket branch**: `fix-typo`", create[2])
        self.assertEqual(create[3], 18)
        self.assertEqual(link, ("link", 40, 5900))
        self.assertEqual(comment[:2], ("comment", 70))
        self.assertIn("#900", comment[2])
        self.assertIn("PR #70: adopted by #900", lines[0])

    def test_two_runs_create_one_ticket(self):
        # Both planned from the same snapshot; the second reads the repository before writing.
        gh = FakeGitHub()
        with redirect_stdout(StringIO()):
            ps.execute([self.ACTION], gh, apply=True, close_merged=False)
            lines = ps.execute([self.ACTION], gh, apply=True, close_merged=False)
        self.assertEqual([w[0] for w in gh.writes], ["create", "link", "comment"])
        self.assertIn("already adopted by #900", lines[0])

    def test_a_dry_run_writes_nothing(self):
        gh = FakeGitHub()
        with redirect_stdout(StringIO()):
            [line] = ps.execute([self.ACTION], gh, apply=False, close_merged=False)
        self.assertEqual(gh.writes, [])
        self.assertIn("PR #70: adopt", line)
        self.assertIn("sprint #40", line)

    def test_the_repository_read_finds_the_marker_or_the_branch_line(self):
        gh = ps.GitHub("acme/app", "t")
        pages = [[{"number": 3, "body": MARKER, "pull_request": {}},
                  {"number": 4, "body": "**Ticket branch**: `fix-typo`"},
                  {"number": 2, "body": MARKER}]]
        calls = []

        def request(method, path, token, payload=None, idempotent=None):
            calls.append((method, path, idempotent))
            return pages.pop(0) if pages else []

        gh._request = request
        self.assertEqual(gh.adopted_ticket(18, 70, "fix-typo"), 2)
        self.assertEqual(calls[0], ("GET", "/repos/acme/app/issues?milestone=18&state=all"
                                           "&per_page=100&page=1", True))
        self.assertIsNone(gh.adopted_ticket(18, 71, "other"))

    def test_the_ticket_and_comment_use_the_issues_api(self):
        gh = ps.GitHub("acme/app", "t")
        calls = []

        def request(method, path, token, payload=None, idempotent=None):
            calls.append((method, path, payload))
            return {"number": 91, "id": 5091}

        gh._request = request
        self.assertEqual(gh.create_issue("T", "B", 18), (91, 5091))
        gh.comment(70, "C")
        self.assertEqual(calls, [
            ("POST", "/repos/acme/app/issues", {"title": "T", "body": "B", "milestone": 18}),
            ("POST", "/repos/acme/app/issues/70/comments", {"body": "C"})])

    def test_the_switch_is_read_from_the_config(self):
        path = IntegrationBranchConfigTest.config(self, {"project_sync_adopt_orphan_prs": True})
        self.assertTrue(ps.adopt_orphan_prs(path))
        self.assertFalse(ps.adopt_orphan_prs(IntegrationBranchConfigTest.config(self, {})))
        self.assertFalse(ps.adopt_orphan_prs(os.path.join(tempfile.gettempdir(), "none-619",
                                                          "config.json")))
        for value in ("yes", 1, None):
            with self.subTest(value=value), self.assertRaises(ps.SyncError):
                ps.adopt_orphan_prs(IntegrationBranchConfigTest.config(
                    self, {"project_sync_adopt_orphan_prs": value}))

    def test_main_passes_the_switch_to_the_plan(self):
        for value in (True, False):
            with self.subTest(value=value), \
                    mock.patch.object(ps, "adopt_orphan_prs", return_value=value), \
                    mock.patch.object(ps, "plan", return_value=[]) as planned:
                code, _, output = MainTest.run_main(
                    self, ["--apply"], {"GITHUB_ACTIONS": "true", "GITHUB_REPOSITORY": "acme/app",
                                        "GITHUB_TOKEN": "t"})
            self.assertEqual(code, 0, output)
            self.assertIs(planned.call_args.kwargs["adopt"], value)

    def test_the_snapshot_reads_the_pr_title_milestone_and_head_repository(self):
        def answer(query, variables):
            connection = next(c for c in ("milestones", "issues", "pullRequests", "refs",
                                          "releases") if f"{c}(" in query)
            nodes = {"pullRequests": [{
                "number": 70, "state": "OPEN", "baseRefName": "dev", "headRefName": "fix-typo",
                "body": "", "isDraft": False, "title": "Fix a typo",
                "milestone": {"number": 18}, "headRepository": {"nameWithOwner": "alice/app"}},
                {"number": 71, "state": "OPEN", "baseRefName": "dev", "headRefName": "x",
                 "body": "", "isDraft": False, "milestone": None, "headRepository": None}],
                "refs": [{"name": "dev"}]}.get(connection, [])
            return {"repository": {connection: {
                "nodes": nodes, "pageInfo": {"hasNextPage": False, "endCursor": None}}}}

        gh, calls = GitHubTest.github(self, answer)
        snap = gh.snapshot()
        self.assertEqual((snap.prs[0].title, snap.prs[0].milestone, snap.prs[0].head_repo),
                         ("Fix a typo", 18, "alice/app"))
        self.assertEqual((snap.prs[1].milestone, snap.prs[1].head_repo), (None, ""))
        self.assertEqual(snap.repo, "acme/app")
        query = next(q for q, _, _ in calls if "pullRequests(" in q)
        self.assertIn("headRepository { nameWithOwner }", query)


class PullRequestFieldTest(unittest.TestCase):
    """The ticket's card names its PR in a `Pull request` text field; no PR gets a row."""

    def test_the_card_names_the_open_pr_before_a_merged_one(self):
        cases = (((pr(7, "OPEN", SPRINT, TICKET),), "#7"),
                 ((pr(7, "MERGED", SPRINT, TICKET), pr(9, "OPEN", SPRINT, "x", "Closes #81")),
                  "#9"),
                 ((pr(7, "MERGED", SPRINT, TICKET), pr(9, "OPEN", SPRINT, "x", "Refs #81")),
                  "#7"),
                 ((pr(7, "CLOSED", SPRINT, TICKET),), ""),
                 ((), ""))
        for prs, expected in cases:
            with self.subTest(prs=prs):
                snap = snapshot(prs)
                self.assertEqual(ps.ticket_pull_request(snap.tickets[81], snap), expected)

    BOARD = {("Issue", 80): ps.BoardItem("PVTI_80", "In review"),
             ("Issue", 81): ps.BoardItem("PVTI_81", "In review"),
             ("Issue", 82): ps.BoardItem("PVTI_82", "Ready"),
             ("PullRequest", 7): ps.BoardItem("PVTI_7", "In review")}

    def fields(self, board, pr_field=True):
        snap = snapshot([pr(7, "OPEN", SPRINT, TICKET)])
        return [a for a in ps.plan(snap, board, pr_field=pr_field)
                if isinstance(a, ps.SetPullRequest)]

    def test_the_field_is_written_where_it_differs(self):
        self.assertEqual(self.fields(self.BOARD), [ps.SetPullRequest(81, "PVTI_81", "#7", None)])
        board = dict(self.BOARD)
        board[("Issue", 81)] = ps.BoardItem("PVTI_81", "In review", "#7")
        self.assertEqual(self.fields(board), [])
        board[("Issue", 81)] = ps.BoardItem("PVTI_81", "In review", "#3")
        self.assertEqual(self.fields(board), [ps.SetPullRequest(81, "PVTI_81", "#7", "#3")])

    def test_without_the_field_nothing_is_written(self):
        self.assertEqual(self.fields(self.BOARD, pr_field=False), [])

    def test_no_pr_is_added_to_the_board_as_a_row(self):
        snap = snapshot([pr(7, "OPEN", SPRINT, TICKET), pr(9, "OPEN", SPRINT, "x", "Refs #82")])
        board = {k: v for k, v in self.BOARD.items() if k[0] == "Issue"}
        actions = ps.plan(snap, board, pr_field=True)
        self.assertFalse([a for a in actions if isinstance(a, ps.SetStatus)
                          and a.number in (7, 9)])

    def test_execute_writes_the_field_only_with_apply(self):
        action = ps.SetPullRequest(81, "PVTI_81", "#7", None)
        for apply, writes in ((False, []), (True, [("pull request", "PVTI_81", "#7")])):
            with self.subTest(apply=apply):
                gh = FakeGitHub()
                with redirect_stdout(StringIO()):
                    [line] = ps.execute([action], gh, apply=apply, close_merged=False)
                self.assertEqual(gh.writes, writes)
                self.assertIn("#81: Pull request", line)
                self.assertIn("#7", line)

    def test_the_board_reads_the_field_and_its_text(self):
        def answer(query, variables):
            if "repositoryOwner" in query:
                return {"repositoryOwner": {"projectV2": {
                    "id": "P1", "field": GitHubTest.STATUS_FIELD,
                    "fields": {"nodes": [{"id": "F_PR", "name": "Pull request",
                                          "dataType": "TEXT"}]}}}}
            return {"node": {"items": {"pageInfo": {"hasNextPage": False, "endCursor": None},
                                       "nodes": [
                {"id": "A", "status": {"name": "Ready"}, "pullRequest": {"text": "#7"},
                 "content": {"__typename": "Issue", "number": 1,
                             "repository": {"nameWithOwner": "acme/app"}}}]}}}

        gh, calls = GitHubTest.github(self, answer)
        self.assertEqual(gh.board(), {("Issue", 1): ps.BoardItem("A", "Ready", "#7")})
        self.assertEqual(gh.pull_request_field(), "F_PR")
        gh.set_pull_request("A", "#9")
        query, token, variables = calls[-1]
        self.assertIn("text: $text", query)
        self.assertEqual((token, variables["field"], variables["text"]), ("p", "F_PR", "#9"))

    @staticmethod
    def github_like(test, fields, error=None):
        """A GitHub whose `_request` answers the board query as GitHub does (#680): naming an
        absent field with `field(name:)` is a NOT_FOUND error beside partial data, not null.
        `error` replaces that answer with another GraphQL error."""
        gh = ps.GitHub("acme/app", "t", "p", "acme", 3)
        names = {f.get("name") for f in fields}

        def request(method, path, token, payload=None, idempotent=None):
            test.assertEqual((method, path), ("POST", "/graphql"))
            query = payload["query"]
            project = {"id": "P1", "field": GitHubTest.STATUS_FIELD,
                       "fields": {"nodes": fields}}
            errors = [error] if error else []
            if 'field(name: "Pull request")' in query:
                project.pop("fields")
                if "Pull request" in names:
                    project["pullRequestField"] = next(f for f in fields
                                                       if f.get("name") == "Pull request")
                else:
                    project["pullRequestField"] = None
                    errors.append({
                        "type": "NOT_FOUND",
                        "path": ["repositoryOwner", "projectV2", "pullRequestField"],
                        "locations": [{"line": 7, "column": 21}],
                        "message": "Could not resolve to a Unions::ProjectV2FieldConfiguration "
                                   "with the name Pull request"})
            result = {"data": {"repositoryOwner": {"projectV2": project}}}
            if errors:
                result["errors"] = errors
            return result

        gh._request = request
        return gh

    def test_a_board_without_the_field_reads_it_as_absent(self):
        others = [{"id": "F_T", "name": "Title", "dataType": "TITLE"}, {},
                  {"id": "F_E", "name": "Estimate", "dataType": "NUMBER"}]
        gh = self.github_like(self, others)
        self.assertIsNone(gh.pull_request_field())
        self.assertEqual(gh._project_fields()[:2], ("P1", "F1"))

    def test_only_a_text_field_named_exactly_pull_request_counts(self):
        near = [{"id": "F_S", "name": "Pull request", "dataType": "SINGLE_SELECT"},
                {"id": "F_L", "name": "pull request", "dataType": "TEXT"},
                {"id": "F_P", "name": "Pull requests", "dataType": "TEXT"}]
        for fields, wanted in ((near, None),
                               (near + [{"id": "F_PR", "name": "Pull request",
                                         "dataType": "TEXT"}], "F_PR")):
            with self.subTest(wanted=wanted):
                self.assertEqual(self.github_like(self, fields).pull_request_field(), wanted)

    def test_any_other_graphql_error_still_fails(self):
        error = {"type": "FORBIDDEN", "path": ["repositoryOwner", "projectV2", "fields"],
                 "message": "Resource not accessible by integration"}
        for fields in ([], [{"id": "F_PR", "name": "Pull request", "dataType": "TEXT"}]):
            with self.subTest(fields=fields):
                gh = self.github_like(self, fields, error)
                with self.assertRaises(ps.SyncError) as raised:
                    gh.pull_request_field()
                self.assertIn("FORBIDDEN", str(raised.exception))

    def test_main_names_a_missing_field_and_plans_without_it(self):
        with mock.patch.object(FakeRepository, "board", return_value={}), \
                mock.patch.object(ps, "plan", return_value=[]) as planned:
            code, _, output = MainTest.run_main(
                self, [], {}, gh_output=lambda *a: MainTest.local_gh(None, *a), number=3)
        self.assertEqual(code, 0, output)
        self.assertIs(planned.call_args.kwargs["pr_field"], False)
        self.assertIn("no `Pull request` text field", output)
        self.assertEqual(output.count("project_board.py --apply"), 1, output)


# ─── Integration branch on the default branch (#749) ─────────────────────────

DEFAULT_TRIGGER = """on:
  create:
  pull_request_target:
    types: [opened, reopened, edited, ready_for_review, converted_to_draft, closed]
    branches: [dev, 'feat/sprint-*']
  release:
    types: [published]
"""
MISSING_WORKFLOW = os.path.join(tempfile.gettempdir(), "no-such-dir-749", "project-sync.yml")
WORKFLOW_ENV = {"GITHUB_ACTIONS": "true", "GITHUB_REPOSITORY": "acme/app", "GITHUB_TOKEN": "t"}


class FilterDriftTest(unittest.TestCase):
    """Each run compares `integration_branch` with the installed workflow's PR filter (#749)."""

    def workflow(self, text):
        with tempfile.NamedTemporaryFile("w", suffix=".yml", delete=False) as handle:
            handle.write(text)
        self.addCleanup(os.unlink, handle.name)
        return handle.name

    def test_reads_the_filter_as_the_component_and_the_installer_write_it(self):
        self.assertEqual(ps.workflow_branches(self.workflow(DEFAULT_TRIGGER)),
                         ["dev", "feat/sprint-*"])
        rendered = DEFAULT_TRIGGER.replace("[dev,", "['main',")
        self.assertEqual(ps.workflow_branches(self.workflow(rendered)), ["main", "feat/sprint-*"])

    def test_a_missing_workflow_has_no_filter(self):
        self.assertIsNone(ps.workflow_branches(MISSING_WORKFLOW))
        self.assertIsNone(ps.filter_drift("main", MISSING_WORKFLOW))

    def test_a_workflow_without_a_pr_filter_raises_no_warning(self):
        path = self.workflow("on:\n  pull_request_target:\n    types: [closed]\n"
                             "  push:\n    branches: [main]\n")
        self.assertIsNone(ps.workflow_branches(path))
        self.assertIsNone(ps.filter_drift("dev", path))

    def test_a_filter_naming_the_integration_branch_raises_no_warning(self):
        path = self.workflow(DEFAULT_TRIGGER)
        self.assertIsNone(ps.filter_drift(None, path))
        self.assertIsNone(ps.filter_drift("dev", path))
        main = self.workflow(DEFAULT_TRIGGER.replace("[dev,", "['main',"))
        self.assertIsNone(ps.filter_drift("main", main))

    def test_a_drifted_filter_names_both_values_the_file_and_the_fix(self):
        path = self.workflow(DEFAULT_TRIGGER)
        warning = ps.filter_drift("main", path)
        self.assertIsNotNone(warning)
        self.assertIn("`main`", warning)
        self.assertIn("dev, feat/sprint-*", warning)
        self.assertIn(path, warning)
        self.assertIn("install.sh", warning)
        self.assertIn("--update", warning)
        # An unset key means `dev`, which the installer then writes.
        drifted = self.workflow(DEFAULT_TRIGGER.replace("[dev,", "['main',"))
        self.assertIn("`dev`", ps.filter_drift(None, drifted))

    def test_main_prints_the_warning_and_still_syncs(self):
        path = self.workflow(DEFAULT_TRIGGER)
        with mock.patch.object(ps, "WORKFLOW_PATH", path), \
                mock.patch.object(ps, "integration_branch", return_value="main"):
            code, writes, output = MainTest.run_main(self, ["--apply", "--close-merged"],
                                                     WORKFLOW_ENV)
        self.assertEqual(code, 0, output)
        self.assertIn(f"::warning::{ps.filter_drift('main', path)}", output)
        self.assertEqual([w[1] for w in writes if w[0] == "close"], [81, 80])

    def test_main_prints_nothing_without_the_workflow(self):
        with mock.patch.object(ps, "WORKFLOW_PATH", MISSING_WORKFLOW), \
                mock.patch.object(ps, "integration_branch", return_value="main"):
            code, _, output = MainTest.run_main(self, ["--apply", "--close-merged"],
                                                WORKFLOW_ENV)
        self.assertEqual(code, 0, output)
        self.assertNotIn("filter", output)

    def test_an_unreadable_workflow_warns_and_the_sync_goes_on(self):
        # A drift check is only a warning: a file that exists but cannot be read (here a
        # directory) must not stop the run (#772 review, #754).
        unreadable = tempfile.mkdtemp()
        self.addCleanup(os.rmdir, unreadable)
        with mock.patch.dict(os.environ, {}, clear=True), redirect_stdout(StringIO()) as out:
            self.assertIsNone(ps.workflow_branches(unreadable))
            self.assertIsNone(ps.filter_drift("main", unreadable))
        lines = out.getvalue().splitlines()
        self.assertEqual(len(lines), 2, lines)
        self.assertTrue(lines[0].startswith(f"Warning: {unreadable} could not be read"), lines)
        self.assertIn("filter was not checked", lines[0])
        with mock.patch.object(ps, "WORKFLOW_PATH", unreadable), \
                mock.patch.object(ps, "integration_branch", return_value="main"):
            code, writes, output = MainTest.run_main(self, ["--apply", "--close-merged"],
                                                     WORKFLOW_ENV)
        self.assertEqual(code, 0, output)
        self.assertIn(f"::warning::{unreadable} could not be read", output)
        self.assertEqual([w[1] for w in writes if w[0] == "close"], [81, 80])


def closed_sprint(prs, tickets=None, integration="main", default="main"):
    """Sprint #80, closed, with open tickets #81 (on TICKET) and #82, its integration branch
    `integration` and the repository's default branch `default`."""
    tickets = tickets or {81: issue(81, body=f"**Ticket branch**: `{TICKET}`"), 82: issue(82)}
    sprint = issue(80, "CLOSED", f"**Sprint branch**: `{SPRINT}`", ["sprint"], tickets)
    return snapshot(prs, tickets=tickets, sprint=sprint, integration_branch=integration,
                    default_branch=default)


# The sprint PR into the default branch `main`: GitHub closes sprint #80 itself on the merge.
INTO_MAIN = pr(90, "MERGED", "main", SPRINT, "Closes #80", merged_at=DAY2)
RESOLVES_81 = pr(7, "MERGED", SPRINT, TICKET, merged_at=DAY1)


class ClosedByMergeTest(unittest.TestCase):
    """A sprint its merged sprint PR closed, where the integration branch is the default branch,
    closes its resolved tickets at once and moves the rest to the backlog (#749)."""

    UNWORKED = ps.MoveToBacklog(82, 80, "no merged PR closes it", "I_82", "I_80")

    def test_its_resolved_tickets_close_and_the_others_move_to_the_backlog(self):
        actions = ps.plan(closed_sprint([INTO_MAIN, RESOLVES_81]), None)
        self.assertEqual(actions, [
            self.UNWORKED, ps.CloseSprint(80, 90, (81,), "", "main", sprint_closed=True)])

    def test_a_sprint_closed_by_hand_without_a_merged_sprint_pr_closes_nothing(self):
        open_pr = pr(90, "OPEN", "main", SPRINT, "Closes #80")
        for prs in ([RESOLVES_81], [open_pr, RESOLVES_81]):
            with self.subTest(prs=prs):
                self.assertEqual(ps.plan(closed_sprint(prs), None), [])

    def test_a_sprint_pr_that_does_not_close_the_sprint_closes_nothing(self):
        refs = pr(90, "MERGED", "main", SPRINT, "Refs #80", merged_at=DAY2)
        self.assertEqual(ps.plan(closed_sprint([refs, RESOLVES_81]), None), [])

    def test_with_dev_a_closed_sprint_keeps_the_release_path(self):
        into_dev = pr(90, "MERGED", "dev", SPRINT, "Closes #80", merged_at=DAY2)
        snap = closed_sprint([into_dev, RESOLVES_81], integration="dev", default="main")
        self.assertEqual(ps.plan(snap, None), [])

    def test_the_release_issue_linked_under_it_is_left_alone(self):
        tickets = {81: issue(81, body=f"**Ticket branch**: `{TICKET}`"),
                   83: issue(83, body=f"**Ticket branch**: `{RELEASE_BRANCH}`")}
        actions = ps.plan(closed_sprint([INTO_MAIN, RESOLVES_81], tickets), None)
        self.assertEqual(actions, [ps.CloseSprint(80, 90, (81,), "", "main", sprint_closed=True)])
        only_release = {83: tickets[83]}
        self.assertEqual(ps.plan(closed_sprint([INTO_MAIN], only_release), None), [])

    def test_a_second_run_changes_nothing(self):
        tickets = {81: issue(81, "CLOSED", f"**Ticket branch**: `{TICKET}`")}
        self.assertEqual(ps.plan(closed_sprint([INTO_MAIN, RESOLVES_81], tickets), None), [])

    def test_its_tickets_get_no_other_status(self):
        board = {("Issue", n): ps.BoardItem(f"PVTI_{n}", "In review") for n in (81, 82)}
        board[("Issue", 80)] = ps.BoardItem("PVTI_80", "Done")
        actions = ps.plan(closed_sprint([INTO_MAIN, RESOLVES_81]), board)
        self.assertFalse([a for a in actions if isinstance(a, ps.SetStatus)], actions)

    def test_execute_closes_the_tickets_and_not_the_closed_sprint(self):
        action = ps.CloseSprint(80, 90, (81,), "", "main", sprint_closed=True)
        gh = FakeGitHub()
        with redirect_stdout(StringIO()):
            lines = ps.execute([action], gh, True, True)
        self.assertEqual([w[1] for w in gh.writes if w[0] == "close"], [81])
        self.assertIn("Sprint #80", lines[0])
        self.assertIn("close #81", lines[0])
        self.assertNotIn("#80,", lines[0])
        with redirect_stdout(StringIO()):
            lines = ps.execute([action], FakeGitHub(), False, False)
        output = "\n".join(lines)
        self.assertIn("gh issue close 81 --comment", output)
        self.assertNotIn("gh issue close 80", output)

    def test_the_snapshot_reads_the_default_branch_for_a_sprint_closed_by_its_pr(self):
        def node(number, state="OPEN", body="", subs=None):
            found = {"number": number, "state": state, "body": body, "id": f"I_{number}",
                     "labels": {"nodes": []}, "repository": {"nameWithOwner": "acme/app"}}
            if subs is not None:
                found["labels"] = {"nodes": [{"name": "sprint"}]}
                found["subIssues"] = {"nodes": subs}
            return found

        def answer(sprint_body):
            def reply(query, variables):
                if "defaultBranchRef" in query:
                    return {"repository": {"defaultBranchRef": {"name": "main"}}}
                connection = next(c for c in ("milestones", "issues", "pullRequests", "refs",
                                              "releases") if f"{c}(" in query)
                nodes = {
                    "issues": [node(80, "CLOSED", f"**Sprint branch**: `{SPRINT}`",
                                    [node(81, body=f"**Ticket branch**: `{TICKET}`")])],
                    "pullRequests": [
                        {"number": 7, "state": "MERGED", "baseRefName": SPRINT,
                         "headRefName": TICKET, "body": "", "isDraft": False, "mergedAt": DAY1},
                        {"number": 90, "state": "MERGED", "baseRefName": "main",
                         "headRefName": SPRINT, "body": sprint_body, "isDraft": False,
                         "mergedAt": DAY2}],
                    "refs": [{"name": "main"}] if "refs/heads/" in query else [],
                }.get(connection, [])
                return {"repository": {connection: {
                    "nodes": nodes, "pageInfo": {"hasNextPage": False, "endCursor": None}}}}
            return reply

        for body, reads in (("Closes #80", 1), ("Refs #80", 0)):
            with self.subTest(body=body):
                gh, calls = GitHubTest.github(self, answer(body))
                gh.integration = "main"
                with redirect_stdout(StringIO()):
                    snap = gh.snapshot()
                self.assertEqual(sum("defaultBranchRef" in str(c[0]) for c in calls), reads)
                closes = [a for a in ps.plan(snap, None) if isinstance(a, ps.CloseSprint)]
                expected = [ps.CloseSprint(80, 90, (81,), "", "main", sprint_closed=True)]
                self.assertEqual(closes, expected if reads else [])


# ─── A reported issue split across several tickets (#754) ────────────────────

RESOLVER_A = "feat/ticket-4.1-part-a"
RESOLVER_B = "fix/ticket-4.2-part-b"


def resolver(number, branch, state="OPEN", reason="", resolves="#5"):
    """A ticket of sprint #80 whose `**Resolves**:` line names reported issue #5."""
    body = f"**Ticket branch**: `{branch}`\n**Resolves**: {resolves}\n\n## Context\n"
    return replace(issue(number, state, body), state_reason=reason)


def split_snapshot(prs=(), a=None, b=None, releases=()):
    """Reported issue #5 in milestone #4, named by tickets #81 and #82 of sprint #80."""
    tickets = {81: a or resolver(81, RESOLVER_A), 82: b or resolver(82, RESOLVER_B)}
    return milestone_snapshot(prs, tickets=tickets, releases=releases)


# Each part merges into the sprint branch; part a's PR also says `Closes #5`, which alone made
# #5 Integrated before every part had landed.
PART_A = pr(7, "MERGED", SPRINT, RESOLVER_A, "Closes #81\nCloses #5")
PART_B = pr(8, "MERGED", SPRINT, RESOLVER_B, "Closes #82")


class SplitReportedIssueTest(unittest.TestCase):
    """A reported issue named by tickets' `**Resolves**:` lines follows them (#754)."""

    def status(self, snap):
        board = {("Issue", n): ps.BoardItem(f"PVTI_n{n}", "Ready") for n in (80, 81, 82)}
        board[("Issue", 5)] = ps.BoardItem("PVTI_n5", "Backlog")
        found = [a.status for a in ps.plan(snap, board)
                 if isinstance(a, ps.SetStatus) and a.number == 5]
        return found[0] if found else "Backlog"

    def test_the_line_is_read_and_a_malformed_one_names_nothing(self):
        cases = [("**Ticket branch**: `x`\n**Resolves**: #5", [5]),
                 ("**Resolves**: #5, #7\r\n", [5, 7]),
                 ("**Resolves**: #5,#7  ", [5, 7]),
                 ("**Resolves**: #5\n**Resolves**: #9", [5, 9]),
                 ("**Resolves**: 5", []), ("**Resolves**: #5 and #7", []),
                 ("**Resolves**:", []), ("**Resolves**: acme/app#5", []),
                 ("Resolves #5", []), ("text **Resolves**: #5", []), ("", []), (None, [])]
        for body, numbers in cases:
            with self.subTest(body=body):
                self.assertEqual(ps.resolved_issues(body), numbers)

    FENCED = [("```\n**Resolves**: #5\n```\n", []),
              ("**Resolves**: #7\n~~~md\n**Resolves**: #5\n~~~\n", [7]),
              ("````\n```\n**Resolves**: #5\n```\n````\n**Resolves**: #9", [9]),
              (" ```\n**Resolves**: #5\n```\n", []),
              ("~~~ a`b\n**Resolves**: #5\n~~~~\n", []),
              ("    ```\n**Resolves**: #5\n", [5])]
    # #1505: only a fence the reader is sure of is skipped, as in scripts/lib/fences.py: a fence
    # indented two or three spaces (it may sit in a list item), an unclosed one, a backtick
    # fence with a backtick in its info string, a fence after a possible HTML block, and a fence
    # line after a line break other than LF, CR or CRLF are read.
    READ = [("   ```\n**Resolves**: #5\n   ```\n", [5]),
            ("- a\n  ```\n**Resolves**: #5\n  ```\n", [5]),
            ("```\n**Resolves**: #5\n``` not a close\n", [5]),
            ("```\n**Resolves**: #5\n", [5]),
            ("```a`\n**Resolves**: #5\n```\n", [5]),
            ("<div>\n\n```\n**Resolves**: #5\n```\n", [5]),
            ("x\x0c```\n**Resolves**: #5\ny\x0c```\n", [5]),
            ("x ```\n**Resolves**: #5\ny ```\n", [5]),
            ("```\r**Resolves**: #5\r```\r**Resolves**: #7", [7])]

    def test_a_fenced_line_names_nothing(self):
        # #804: the sync reads the lines scripts/sprint_issues.py checks, so a `**Resolves**:`
        # line inside a code fence (an example in a ticket body) counts for neither (#794).
        for body, numbers in self.FENCED:
            with self.subTest(body=body):
                self.assertEqual(ps.resolved_issues(body), numbers)

    def test_a_fence_the_reader_is_not_sure_of_is_read(self):
        for body, numbers in self.READ:
            with self.subTest(body=body):
                self.assertEqual(ps.resolved_issues(body), numbers)

    def test_the_fence_rule_matches_the_shared_fence_reader(self):
        # The component ships alone (as .github/scripts/project_sync.py), so it mirrors
        # `scripts/lib/fences.py` instead of importing it; in the template checkout both agree.
        script = os.path.join(os.path.dirname(__file__), "..", "..", "..", "scripts", "lib",
                              "fences.py")
        if not os.path.isfile(script):
            self.skipTest("scripts/lib/fences.py is not in this checkout")
        import importlib.util
        spec = importlib.util.spec_from_file_location("shared_fences", script)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.assertEqual(ps.FENCE.pattern, module.FENCE.pattern)
        bodies = [body for body, _ in self.FENCED + self.READ] + [
            "", None, "a\n```\nb\n```\nc\n~~~~\nd", "a\r\n```\r\nb\r\n```\r\nc\r\n",
            "<!--\n```\nb\n```\n-->\n```\nc\n```\n", "> ```\n> b\n> ```\n"]
        for body in bodies:
            with self.subTest(body=body):
                self.assertEqual(list(ps.unfenced_lines(body)), list(module.unfenced_lines(body)))

    def test_one_part_integrated_and_one_open_leaves_it_in_progress(self):
        self.assertEqual(self.status(split_snapshot([PART_A])), "In progress")
        self.assertEqual(self.status(split_snapshot()), "Backlog")

    def test_every_part_integrated_makes_it_integrated(self):
        self.assertEqual(self.status(split_snapshot([PART_A, PART_B])), "Integrated")
        # A part closed as completed is Done, which counts too.
        done = resolver(82, RESOLVER_B, "CLOSED", "COMPLETED")
        self.assertEqual(self.status(split_snapshot([PART_A], b=done)), "Integrated")

    def test_the_release_closes_it_before_the_milestone_once_every_part_landed(self):
        snap = split_snapshot([PART_A, PART_B], releases=["v3.6.1"])
        self.assertEqual(ps.plan(snap, None), [ps.CloseMilestone(4, PATCH, (5,), "v3.6.1")])
        actions = ps.plan(split_snapshot([PART_A], releases=["v3.6.1"]), None)
        self.assertEqual([type(a) for a in actions], [ps.KeepMilestoneOpen])
        self.assertIn("#5 (In progress)", actions[0].reason)

    def test_a_part_closed_as_not_planned_neither_counts_nor_blocks(self):
        for reason in ("NOT_PLANNED", "DUPLICATE"):
            with self.subTest(reason=reason):
                dropped = resolver(82, RESOLVER_B, "CLOSED", reason)
                self.assertEqual(self.status(split_snapshot([PART_A], b=dropped)), "Integrated")
                self.assertEqual(self.status(split_snapshot(b=dropped)), "Backlog")

    def test_every_part_not_planned_keeps_it_open_and_names_it(self):
        a = resolver(81, RESOLVER_A, "CLOSED", "NOT_PLANNED")
        b = resolver(82, RESOLVER_B, "CLOSED", "NOT_PLANNED")
        # Even a merged PR that says `Closes #5` does not integrate it then.
        snap = split_snapshot([PART_A], a=a, b=b, releases=["v3.6.1"])
        actions = ps.plan(snap, None)
        self.assertIn(ps.ResolversNotPlanned(5, (81, 82)), actions)
        kept = [a for a in actions if isinstance(a, ps.KeepMilestoneOpen)]
        self.assertEqual(len(kept), 1)
        self.assertIn("#5 (Backlog)", kept[0].reason)
        self.assertEqual(self.status(split_snapshot([PART_A], a=a, b=b)), "Backlog")
        with redirect_stdout(StringIO()):
            lines = ps.execute([ps.ResolversNotPlanned(5, (81, 82))], FakeGitHub(), True, True)
        self.assertEqual(len(lines), 1)
        self.assertIn("#5", lines[0])
        self.assertIn("#81, #82", lines[0])
        self.assertIn("not planned", lines[0])

    def test_without_the_line_nothing_changes(self):
        tickets = {81: issue(81, body=f"**Ticket branch**: `{RESOLVER_A}`"), 82: issue(82)}
        snap = milestone_snapshot([PART_A], tickets=tickets)
        self.assertEqual(self.status(snap), "Integrated")
        self.assertNotIn(ps.ResolversNotPlanned, [type(a) for a in ps.plan(snap, None)])
        # A ticket that names another issue leaves #5 to its own PRs.
        other = {81: resolver(81, RESOLVER_A, resolves="#6"), 82: issue(82)}
        self.assertEqual(self.status(milestone_snapshot([PART_A], tickets=other)), "Integrated")

    def test_a_naming_ticket_under_no_sprint_keeps_it_open_until_it_lands(self):
        # #86 is in the milestone but under no sprint, as #786 was for #747 (#794): #5 follows
        # it, however a PR of #5's own reads, and a release keeps the milestone open for it.
        naming = resolver(86, "fix/ticket-4.3-naming")
        issues = {5: issue(5), 86: naming}
        own = pr(6, "MERGED", "dev", "fix/reported", "Closes #5")
        landed = pr(9, "MERGED", "dev", "fix/ticket-4.3-naming", "Closes #86")
        self.assertEqual(self.status(milestone_snapshot([own], issues=issues)), "Backlog")
        opened = replace(landed, state="OPEN")
        self.assertEqual(self.status(milestone_snapshot([own, opened], issues=issues)),
                         "In progress")
        actions = ps.plan(milestone_snapshot([own], issues=issues, releases=["v3.6.1"]), None)
        kept = [a for a in actions if isinstance(a, ps.KeepMilestoneOpen)]
        self.assertEqual(len(kept), 1)
        self.assertIn("#5 (Backlog)", kept[0].reason)
        self.assertEqual(self.status(milestone_snapshot([own, landed], issues=issues)),
                         "Integrated")

    def test_the_snapshot_reads_the_state_reason(self):
        def answer(query, variables):
            connection = next(c for c in ("milestones", "issues", "pullRequests", "refs",
                                          "releases") if f"{c}(" in query)
            nodes = {
                "milestones": [{"number": 18, "title": "M18 — Lanes (v0.25.0)", "issues": {
                    "nodes": [{"number": 5, "state": "CLOSED", "stateReason": "NOT_PLANNED",
                               "body": "", "id": "I_5", "labels": {"nodes": []}},
                              {"number": 6, "state": "OPEN", "body": "", "id": "I_6",
                               "labels": {"nodes": []}}]}}],
                "refs": [{"name": "dev"}],
            }.get(connection, [])
            return {"repository": {connection: {
                "nodes": nodes, "pageInfo": {"hasNextPage": False, "endCursor": None}}}}

        gh, calls = GitHubTest.github(self, answer)
        with redirect_stdout(StringIO()):
            snap = gh.snapshot()
        self.assertEqual(snap.milestone_issues[5].state_reason, "NOT_PLANNED")
        self.assertEqual(snap.milestone_issues[6].state_reason, "")
        self.assertTrue(all("stateReason" in q for q, _, _ in calls if "issues(" in q))


class BoardPaginationAndCardinalityTest(unittest.TestCase):
    """Tests for board query multi-page pagination, cardinality bounds, and documentation."""

    def test_board_query_paginates_multiple_pages(self):
        calls = []

        def answer(query, variables):
            calls.append((query, variables))
            if "repositoryOwner" in query:
                return {"repositoryOwner": {"projectV2": {"id": "P1", "field": GitHubTest.STATUS_FIELD}}}
            cursor = variables.get("cursor")
            if cursor is None:
                return {"node": {"items": {
                    "pageInfo": {"hasNextPage": True, "endCursor": "cursor_page_1"},
                    "nodes": [
                        {"id": "I1", "type": "ISSUE",
                         "status": {"name": "In progress"},
                         "pullRequest": {"text": "Closes #1"},
                         "content": {"__typename": "Issue", "number": 1,
                                     "repository": {"nameWithOwner": "ntsrigaud/skills"}}},
                    ]}}}
            elif cursor == "cursor_page_1":
                return {"node": {"items": {
                    "pageInfo": {"hasNextPage": False, "endCursor": None},
                    "nodes": [
                        {"id": "I2", "type": "ISSUE",
                         "status": {"name": "Ready"},
                         "pullRequest": None,
                         "content": {"__typename": "Issue", "number": 2,
                                     "repository": {"nameWithOwner": "ntsrigaud/skills"}}},
                    ]}}}
            raise AssertionError(f"Unexpected cursor {cursor}")

        gh = ps.GitHub("ntsrigaud/skills", "tok", "proj_tok", "ntsrigaud", 14)
        gh._graphql = lambda query, token=None, idempotent=False, **variables: answer(query, variables)

        items = gh.board()
        self.assertEqual(len(items), 2)
        self.assertEqual(items[("Issue", 1)], ps.BoardItem("I1", "In progress", "Closes #1"))
        self.assertEqual(items[("Issue", 2)], ps.BoardItem("I2", "Ready", None))
        self.assertEqual(gh.board_counts, (2, 2, 2))
        # Verify query_filter was passed to both page queries
        page_queries = [c for c in calls if "items(" in c[0]]
        self.assertEqual(len(page_queries), 2)
        self.assertEqual(page_queries[0][1].get("query_filter"), "-status:Done")
        self.assertEqual(page_queries[1][1].get("query_filter"), "-status:Done")
        self.assertEqual(page_queries[1][1].get("cursor"), "cursor_page_1")

    def test_board_warns_when_cardinality_reaches_or_exceeds_threshold(self):
        out = StringIO()
        with redirect_stdout(out), mock.patch.object(sys, "argv", ["project_sync.py"]), \
             mock.patch.dict(os.environ, {"PROJECT_TOKEN": "fake-token", "GITHUB_TOKEN": "fake-token", "GITHUB_REPOSITORY": "ntsrigaud/skills"}):
            with mock.patch("project_sync.GitHub") as mock_gh_cls:
                instance = mock.MagicMock()
                mock_gh_cls.return_value = instance
                instance.board.return_value = {("Issue", 1): ps.BoardItem("I1", "Ready")}
                instance.board_counts = (250, 250, 250)
                instance.pull_request_field.return_value = "F_PR"
                instance.snapshot.return_value = ps.Snapshot([], {}, [])
                with mock.patch("project_sync.plan", return_value=[]), \
                     mock.patch("project_sync.execute"):
                    ps.main(["--owner", "ntsrigaud", "--project", "14"])
        output = out.getvalue()
        self.assertIn("Board cardinality is high (250 items listed, recommended < 200)", output)
        self.assertIn("Archive closed cards older than 14-30 days", output)

    def test_board_does_not_warn_when_cardinality_under_threshold(self):
        out = StringIO()
        with redirect_stdout(out), mock.patch.object(sys, "argv", ["project_sync.py"]), \
             mock.patch.dict(os.environ, {"PROJECT_TOKEN": "fake-token", "GITHUB_TOKEN": "fake-token", "GITHUB_REPOSITORY": "ntsrigaud/skills"}):
            with mock.patch("project_sync.GitHub") as mock_gh_cls:
                instance = mock.MagicMock()
                mock_gh_cls.return_value = instance
                instance.board.return_value = {("Issue", 1): ps.BoardItem("I1", "Ready")}
                instance.board_counts = (50, 50, 50)
                instance.pull_request_field.return_value = "F_PR"
                instance.snapshot.return_value = ps.Snapshot([], {}, [])
                with mock.patch("project_sync.plan", return_value=[]), \
                     mock.patch("project_sync.execute"):
                    ps.main(["--owner", "ntsrigaud", "--project", "14"])
        output = out.getvalue()
        self.assertNotIn("Board cardinality is high", output)

    def test_board_archiving_and_query_optimization_documentation(self):
        doc_path = os.path.join(os.path.dirname(__file__), "..", "..", "..",
                                ".agents", "skills", "setup", "references", "6-project-board-sync.md")
        self.assertTrue(os.path.isfile(doc_path), f"Documentation file not found at {doc_path}")
        with open(doc_path, "r", encoding="utf-8") as f:
            content = f.read()

        self.assertRegex(content, r"14[–-]30 days", "Doc should mention 14-30 days archiving threshold")
        self.assertRegex(content, r"[Nn]\s*<\s*200|cardinality.*200", "Doc should mention cardinality bound (N < 200)")
        self.assertIn("-status:Done", content, "Doc should document -status:Done filter used by GitHub.board()")


if __name__ == "__main__":
    unittest.main()
