#!/usr/bin/env python3
"""Report flow metrics for a sprint or a milestone from GitHub state (#957).

The maintainer reads it in the sprint review (`agile-workflow` Section 5) to see where tickets
wait and how often they need rework. Per ticket of the sprint issue (its sub-issues) it prints:

- cycle time: from the branch's earliest activity entry to the merge of its pull request;
- review wait: from the PR being ready for review to its first review verdict;
- merge wait: from the last `APPROVE` at or before the merge to the merge;
- `CHANGES` rounds: the `REVIEW-VERDICT: CHANGES` verdicts on the PR;
- rebases: every `head_ref_force_pushed` event on the PR timeline, including a force push that
  only amends a fix round;

and, per sprint, the median and the 85th percentile (p85, linear interpolation) of each over the
merged tickets. `--milestone <title>` reports every sprint issue (label `sprint`) of that
milestone, then the same statistics over all their merged tickets. A milestone with no sprint
issues prints a 0-sprint summary and exits 0.

Sources and their limits:
- The ticket branch is the one the first line of the ticket names (`**Ticket branch**:`). Its PR
  is the one from that branch (in this repository) whose body names the ticket with `Closes`
  or `Refs`, or any PR from that branch when none names it; a merged PR wins over an open one,
  and an open one over one closed unmerged.
- The start is the earliest activity entry of any type for the branch's ref (not only
  `branch_creation` or `push`; the Lead's dispatch creates the branch at the sprint tip), or the
  PR's creation when that is earlier or the API lists nothing for the ref (`start_source` says
  `activity` or `pr`). A branch name reused for an earlier attempt starts at that attempt.
- Ready is the first `ready_for_review` event, else the PR's creation (a PR still in draft has
  none). A verdict is a timeline `commented` event or a `reviewed` event (a PR review) whose
  body has a `REVIEW-VERDICT:` line, read by `scripts/lib/verdicts.py` as the merge helper
  reads it (#1158). A comment is timed by `created_at` and a review by `submitted_at`. Its
  author is not checked here (the merge helper does that). The same post made as a
  comment and as a PR review (equal bodies once line endings, trailing whitespace, and edge
  blank lines are normalised) counts once; other findings on the same head are two. Every `CHANGES` verdict is a round,
  as the merge helper counts them; only a verdict with a `REVIEWED-HEAD: <sha>` line times the
  review wait or the merge wait. A word other than `APPROVE` or `CHANGES` is a verdict that
  neither approves nor counts as a round.

GitHub calls: two for a sprint issue (the issue, its sub-issues), and per ticket at most three
paginated reads (the branch's PRs, the ref's activity, the PR timeline; a ticket without a PR
needs one, a ticket without a branch line none); `--milestone` adds two (the milestones, the
milestone's sprint issues). It only reads: every call is a GET.

Exit codes: 0 reported; 2 usage error (an unknown milestone among them); 3 a gh call failed (the
call is named).

Usage: scripts/flow_metrics.py (--sprint <issue> | --milestone <title>) [--format text|csv]
"""
import argparse
import csv
import re
import statistics
import sys
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parent))
from agent_records import csv_cell  # noqa: E402
from lib.branches import ticket_line_branch  # noqa: E402
from lib.verdicts import (  # noqa: E402
    COMMENT, REVIEW, approves, changes_rounds, distinct)
from sprint_issues import GhError, gh_json, repository  # noqa: E402

METRICS = ("cycle_hours", "review_wait_hours", "merge_wait_hours", "changes_rounds", "rebases")
COLUMNS = ("sprint", "ticket", "title", "pr", "state", "start_source", "start", "ready",
           "first_verdict", "last_approve", "merged") + METRICS
LABELS = {"cycle_hours": "cycle", "review_wait_hours": "review wait",
          "merge_wait_hours": "merge wait", "changes_rounds": "CHANGES rounds",
          "rebases": "rebases"}


class UsageError(Exception):
    """The arguments name nothing to report."""


def listed(endpoint):
    """Every item of a paginated list endpoint, in one `gh api --paginate --slurp` call."""
    pages = gh_json("api", "--paginate", "--slurp", endpoint)
    return [item for page in pages if isinstance(page, list) for item in page]


def when(text):
    return datetime.fromisoformat(text.replace("Z", "+00:00")) if text else None


def hours(start, end):
    if start is None or end is None:
        return None
    return (end - start).total_seconds() / 3600


def stats(values):
    """(median, p85) of `values`, with p85 linearly interpolated; (None, None) for none."""
    ordered = sorted(values)
    if not ordered:
        return None, None
    if len(ordered) == 1:
        return ordered[0], ordered[0]
    position = 0.85 * (len(ordered) - 1)
    low = int(position)
    high = min(low + 1, len(ordered) - 1)
    p85 = ordered[low] + (ordered[high] - ordered[low]) * (position - low)
    return statistics.median(ordered), round(p85, 10)


def names_ticket(body, number):
    return re.search(rf"\b(?:closes|refs)\s+#{number}\b", body or "", re.IGNORECASE) is not None


def pick_pull(pulls, number):
    naming = [p for p in pulls if names_ticket(p.get("body"), number)]
    candidates = naming or pulls
    if not candidates:
        return None

    def rank(pr):
        merged = bool(pr.get("merged_at"))
        opened = (pr.get("state") or "").lower() == "open"
        return (merged, opened, pr.get("created_at") or "")
    return max(candidates, key=rank)


def posts(timeline):
    """(time, kind, body) of each timed comment or PR review, oldest first."""
    found = []
    for item in timeline:
        event = item.get("event")
        if event == "commented":
            stamp, kind = item.get("created_at"), COMMENT
        elif event == "reviewed":
            stamp, kind = item.get("submitted_at"), REVIEW
        else:
            continue
        at = when(stamp)
        if at is not None:
            found.append((at, kind, item.get("body") or ""))
    return sorted(found, key=lambda post: (post[0], post[2]))


def verdicts(timeline):
    """(time, verdict) of each distinct verdict with a head, oldest first."""
    return [(at, verdict) for at, _, verdict in distinct(posts(timeline))
            if verdict.head is not None]


def ticket_metrics(repo, issue):
    """The metrics row of ticket `issue` (a sub-issue as the REST API returns it)."""
    number = issue["number"]
    row = {"ticket": f"#{number}", "title": issue.get("title") or ""}
    branch = ticket_line_branch(issue.get("body") or "")
    if not branch:
        return {**row, "state": "no ticket branch"}
    owner = repo.split("/")[0]
    head = quote(f"{owner}:{branch}", safe="")
    pulls = listed(f"repos/{repo}/pulls?state=all&head={head}&per_page=100")
    pr = pick_pull(pulls, number)
    if pr is None:
        return {**row, "state": "no PR"}
    activity = listed(f"repos/{repo}/activity?ref={quote('refs/heads/' + branch, safe='')}"
                      "&per_page=100")
    timeline = listed(f"repos/{repo}/issues/{pr['number']}/timeline?per_page=100")

    created = when(pr.get("created_at"))
    pushed = [when(a.get("timestamp")) for a in activity if a.get("timestamp")]
    start, source = created, "pr"
    if pushed and (created is None or min(pushed) <= created):
        start, source = min(pushed), "activity"
    merged = when(pr.get("merged_at"))
    readies = sorted(when(e.get("created_at")) for e in timeline
                     if e.get("event") == "ready_for_review" and e.get("created_at"))
    ready = readies[0] if readies else (None if pr.get("draft") else created)
    found = verdicts(timeline)
    first = found[0][0] if found else None
    approvals = [at for at, verdict in found
                 if approves(verdict) and (merged is None or at <= merged)]
    last_approve = approvals[-1] if approvals else None
    state = "merged" if merged else (pr.get("state") or "").lower() or "unknown"
    if state == "closed":
        state = "closed unmerged"
    return {**row, "pr": f"#{pr['number']}", "state": state, "start_source": source,
            "start": start, "ready": ready, "first_verdict": first,
            "last_approve": last_approve, "merged": merged,
            "cycle_hours": hours(start, merged), "review_wait_hours": hours(ready, first),
            "merge_wait_hours": hours(last_approve, merged),
            "changes_rounds": changes_rounds(posts(timeline)),
            "rebases": sum(1 for e in timeline if e.get("event") == "head_ref_force_pushed")}


def sprint_report(repo, number):
    issue = gh_json("api", f"repos/{repo}/issues/{number}")
    tickets = listed(f"repos/{repo}/issues/{number}/sub_issues?per_page=100")
    rows = [{**ticket_metrics(repo, t), "sprint": f"#{number}"} for t in tickets]
    return {"number": number, "title": issue.get("title") or "", "rows": rows}


def summary(rows):
    """{metric: (median, p85)} over the merged tickets of `rows`."""
    merged = [r for r in rows if r.get("state") == "merged"]
    return {m: stats([r[m] for r in merged if r.get(m) is not None]) for m in METRICS}


def milestone_sprints(repo, title):
    milestones = listed(f"repos/{repo}/milestones?state=all&per_page=100")
    found = next((m for m in milestones if m.get("title") == title), None)
    if found is None:
        raise UsageError(f"no milestone titled {title!r} in {repo}")
    issues = listed(f"repos/{repo}/issues?milestone={found['number']}&state=all&labels=sprint"
                    "&per_page=100")
    return sorted(i["number"] for i in issues if "pull_request" not in i)


def show(value, metric=None):
    if value is None or value == "":
        return "-" if metric else ""
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%dT%H:%M:%SZ")
    if isinstance(value, float):
        return f"{value:.1f}"
    return str(value)


def render_text(sprints, milestone=None):
    lines = []
    for report in sprints:
        rows = report["rows"]
        merged = sum(1 for r in rows if r.get("state") == "merged")
        lines.append(f"Sprint #{report['number']}: {report['title']}")
        if not rows:
            lines.append("  no tickets")
            lines.append("")
            continue
        lines.append(f"  {'ticket':<8}{'PR':<8}{'state':<18}{'cycle h':>8}{'review h':>10}"
                     f"{'merge h':>9}{'CHANGES':>9}{'rebases':>9}  start")
        for r in rows:
            lines.append(f"  {r['ticket']:<8}{r.get('pr', '') or '-':<8}{r['state']:<18}"
                         f"{show(r.get('cycle_hours'), 1):>8}"
                         f"{show(r.get('review_wait_hours'), 1):>10}"
                         f"{show(r.get('merge_wait_hours'), 1):>9}"
                         f"{show(r.get('changes_rounds'), 1):>9}{show(r.get('rebases'), 1):>9}"
                         f"  {r.get('start_source') or '-'}")
        lines.append(f"  {len(rows)} tickets, {merged} merged; median and p85 over the merged:")
        lines.extend(summary_lines(summary(rows)))
        lines.append("")
    if milestone is not None:
        rows = [r for report in sprints for r in report["rows"]]
        merged = sum(1 for r in rows if r.get("state") == "merged")
        lines.append(f"Milestone {milestone}: {len(sprints)} sprints, {len(rows)} tickets, "
                     f"{merged} merged; median and p85 over the merged:")
        lines.extend(summary_lines(summary(rows)))
    return "\n".join(lines).rstrip("\n") + "\n"


def summary_lines(totals):
    return [f"    {LABELS[m]:<15} median {show(totals[m][0], 1):>6}  p85 {show(totals[m][1], 1):>6}"
            for m in METRICS]


def csv_rows(sprints, milestone=None):
    yield list(COLUMNS)
    for report in sprints:
        for r in report["rows"]:
            yield [show(r.get(column)) for column in COLUMNS]
        totals = summary(report["rows"])
        for index, name in enumerate(("median", "p85")):
            yield [show({"sprint": f"#{report['number']}", "ticket": name,
                         **{m: totals[m][index] for m in METRICS}}.get(c)) for c in COLUMNS]
    if milestone is not None:
        totals = summary([r for report in sprints for r in report["rows"]])
        for index, name in enumerate(("median", "p85")):
            yield [show({"sprint": "milestone", "ticket": name,
                         **{m: totals[m][index] for m in METRICS}}.get(c)) for c in COLUMNS]


def issue_number(text):
    try:
        number = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not an issue number: {text}")
    if number < 1:
        raise argparse.ArgumentTypeError(f"not an issue number: {text}")
    return number


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--sprint", type=issue_number, metavar="ISSUE",
                        help="the sprint issue whose ticket sub-issues to report")
    target.add_argument("--milestone", metavar="TITLE",
                        help="report every sprint issue (label sprint) of this milestone")
    parser.add_argument("--format", choices=("text", "csv"), default="text")
    args = parser.parse_args(argv)
    try:
        repo = repository()
        numbers = [args.sprint] if args.sprint else milestone_sprints(repo, args.milestone)
        sprints = [sprint_report(repo, number) for number in numbers]
    except UsageError as error:
        print(f"Error: {error}", file=sys.stderr)
        return 2
    except GhError as error:
        print(f"Error: {error}", file=sys.stderr)
        return 3
    if args.format == "csv":
        writer = csv.writer(sys.stdout, lineterminator="\n")
        for row in csv_rows(sprints, args.milestone):
            writer.writerow([csv_cell(cell) for cell in row])
    else:
        sys.stdout.write(render_text(sprints, args.milestone))
    return 0


if __name__ == "__main__":
    sys.exit(main())
