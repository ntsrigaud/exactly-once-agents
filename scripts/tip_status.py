#!/usr/bin/env python3
"""Check that CI passed on the exact tip of a branch (#540).

The Integrator verifies a sprint from its tip's CI, and the Lead starts the Integrator only on a
green tip (agent-delivery Sections 11 and 14): `python3 scripts/tip_status.py <branch>
[--timeout N] [--interval N]`, read-only. Without `--timeout` it reads once; with it, it waits
for the tip's checks within the bound of `scripts/pr_wait.py`, for repeated foreground calls.

The tip passes only when all of these hold on the exact commit the branch points at:

- the newest push run of the Quality Gate (`ci.yml`) on the branch is on that commit and
  concluded `success`, and its `Universal Quality Gate` job concluded `success`: a workflow run
  concludes `success` although a job was skipped, and a pull_request run on the same commit is
  another check, so neither stands in for it;
- every other check run, Actions run, and commit status of the commit passed, skipped and
  neutral ones included, as in `scripts/pr_wait.py`. Actions runs are judged too, because a run
  still queued, or one that failed before starting, has no check run yet.

The one exception is a run a concurrency queue replaced: it ended `cancelled` and never had a
job, so it ran nothing that could fail. Such a run is named and left out of the judging (#561,
template ADR 0056). Its jobs are read for every attempt, because a check run may appear after the
check-run list was read, so its absence there proves nothing; a failed or partial read is a `gh`
error. A run of the Quality Gate's workflow, on any event or branch, is never left out, and
without a push run the gate's workflow id is unknown, so nothing is. The last line names how many
runs were left out and which, so whoever cites it carries the limit: a non-gate run cancelled
before any job may mean that workflow never ran on the tip.

A green push gate may still have skipped the policy suite: Gate 1b of `ci.yml` then writes a
notice annotation that opens with `Agent policy tests skipped:` and holds the rule (#1866). Only
when the tip would pass, the annotations of the gate job's check run are read, every page of
them, once per judged tip; a read that fails, holds fewer annotations than the job's
`output.annotations_count`, or holds a malformed entry is a `gh` error. The PASSED line then
names the skipped suite with its rule, so whoever cites it carries the limit: that run is no
proof that the suite ran. A gate that ran an older ci.yml without the notice cannot be told apart
from a run of the suite, so its PASSED line says nothing of a skip.

So a tip with no check runs yet, with only skipped runs, or whose newest push run is on an older
commit (stale) never passes. This is not gate `tip` of `scripts/agent_merge.py` (`check_tip`),
which accepts an older verified commit plus a few merges: this script shares that helper's reads
and check identity, a check being one job of one workflow for one event with the newest entry
winning and a skipped or neutral entry never superseding one that did not pass (#541), but none
of its verdicts.

Here a push entry is also one branch's: a push of the same commit to another branch never
supersedes an entry of this one. Both are judged, so a red or pending run of this commit on
another branch blocks this tip too (template ADR 0054). A check run reaches its branch through
its Actions run; one with no Actions run keeps the helper's key.

The branch is read before and after the other reads, so a head that moves during a read is
named rather than judged. A failed, partial, malformed, or hung read (GH_TIMEOUT seconds per
`gh` call) is a `gh` error, never a pass.

Every read goes through `scripts/lib/commands.py`, as in `scripts/pr_wait.py` (#1620): a rate
limit is waited out within --timeout (none without it), else exit 4; a repeated REST read, such
as the branch's second read in a poll, sends its stored ETag; and the wait between polls starts
at --interval, grows by half while the summary line stays the same, up to 120 s, with 20% of
jitter either way.

Exit codes, as in `scripts/pr_wait.py`:
  0  the tip is green: the run and the check count are named on the last line
  1  a check failed or was cancelled (named on the last line); the wait stops at once
  2  still pending, unproven, or stale when --timeout ran out (the reasons are named), or the
     head moved (both heads are named: check the new tip)
  3  usage error, or gh could not be read
  4  a rate limit outlasts --timeout (`RATE LIMITED: retry after <n> s`): run it again then
"""
import argparse
import json
import random
import re
import sys
import time
from pathlib import Path
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parent))
import agent_merge  # noqa: E402
import pr_wait  # noqa: E402
from lib import commands  # noqa: E402

# The merge helper's reads carry no time limit of their own; here they run under pr_wait's, so a
# hung `gh` cannot outlast the wait's bound.
agent_merge.gh = pr_wait.gh

GATE_JOB = "Universal Quality Gate"
# The opening of the notice Gate 1b of ci.yml writes when it skips the policy suite (#1866).
SKIP_NOTICE = "Agent policy tests skipped:"
FULL_SHA = re.compile(r"^[0-9a-f]{40}$")
BRANCH = re.compile(r"^[A-Za-z0-9._-]+(/[A-Za-z0-9._-]+)*$")
STATUS_STATES = {"success": "passed", "pending": "pending", "failure": "failed",
                 "error": "failed"}


def branch_name(text):
    if text.startswith("-") or ".." in text or not BRANCH.match(text):
        raise argparse.ArgumentTypeError(f"{text!r} is not a branch name")
    return text


def refuse(reason):
    raise agent_merge.Refused("github", reason)


def text_of(entry, key, what):
    value = agent_merge.field(entry, key, what)
    if not isinstance(value, str) or not value:
        refuse(f"{what} {key} is not a non-empty string")
    return value


def check_progress(entry, what):
    """A status, and the conclusion a completed entry must carry: GitHub writes it last, so a
    completed entry without one is malformed, never a result."""
    if text_of(entry, "status", what) == "completed":
        text_of(entry, "conclusion", what)
    else:
        agent_merge.field(entry, "conclusion", what)


def tip_of(branch):
    """The commit the branch points at, from the exact ref (a tag of that name is another ref)."""
    ref = agent_merge.gh_json("api", f"repos/{{owner}}/{{repo}}/git/ref/heads/"
                                     f"{quote(branch, safe='/')}")
    target = agent_merge.field(ref, "object", "branch ref")
    head = text_of(target, "sha", "branch ref object")
    if (agent_merge.field(ref, "ref", "branch ref") != f"refs/heads/{branch}"
            or agent_merge.field(target, "type", "branch ref object") != "commit"
            or not FULL_SHA.match(head)):
        refuse(f"the ref of {branch} is not a branch at a full commit SHA")
    return head


def head_statuses(head):
    """The commit statuses of a head as (context, state), every page of them: GitHub's combined
    status already holds the latest one per context."""
    pages = agent_merge.json_pages(
        pr_wait.gh("api", "--paginate",
                   f"repos/{{owner}}/{{repo}}/commits/{head}/status?per_page=100"),
        "the commit status list")
    if not pages:
        refuse("the commit status list came back empty")
    found, total = {}, 0
    for page in pages:
        entries = agent_merge.field(page, "statuses", "combined status payload")
        count = agent_merge.field(page, "total_count", "combined status payload")
        if type(count) is not int or not isinstance(entries, list):
            refuse("the combined status payload has no count or list")
        total = max(total, count)
        for entry in entries:
            state = text_of(entry, "state", "commit status")
            if state not in STATUS_STATES:
                refuse(f"commit status state {state!r} is unknown")
            context = text_of(entry, "context", "commit status")
            if context in found:
                refuse(f"commit status context {context!r} is repeated: the combined status "
                       f"holds one entry per context")
            found[context] = state
    if len(found) < total:
        raise agent_merge.Refused("checks", f"read {len(found)} of {total} commit statuses on "
                                            f"{head[:12]}: a partial list is not judged")
    return found


def newest_push_gate(branch):
    """The newest push run of the Quality Gate on the branch, or None when it has none."""
    payload = agent_merge.gh_json(
        "api", f"repos/{{owner}}/{{repo}}/actions/workflows/{agent_merge.CI_WORKFLOW}/runs"
               f"?branch={quote(branch, safe='')}&event=push"
               f"&per_page={agent_merge.PUSH_RUN_WINDOW}")
    entries = agent_merge.field(payload, "workflow_runs", "workflow runs payload")
    total = agent_merge.field(payload, "total_count", "workflow runs payload")
    if type(total) is not int or not isinstance(entries, list):
        refuse("the workflow runs payload has no count or list")
    if len(entries) < min(total, agent_merge.PUSH_RUN_WINDOW):
        raise agent_merge.Refused("checks", f"read {len(entries)} of {total} push runs on "
                                            f"{branch}: a partial list is not judged")
    for entry in entries:
        for key in ("id", "check_suite_id", "workflow_id"):
            if type(agent_merge.field(entry, key, "push run")) is not int:
                refuse(f"push run {key} is not a number")
        text_of(entry, "head_sha", "push run")
        check_progress(entry, "push run")
        if entry.get("event") != "push" or entry.get("head_branch") != branch:
            refuse(f"run {entry['id']} is not a push run of {branch}")
    return max(entries, key=lambda entry: entry["id"], default=None)


def has_jobs(run_id):
    """Whether a run ever had a job, in any attempt: the default filter holds only the latest."""
    what = f"the job list of run {run_id}"
    pages = agent_merge.json_pages(
        pr_wait.gh("api", "--paginate",
                   f"repos/{{owner}}/{{repo}}/actions/runs/{run_id}/jobs?filter=all&per_page=100"),
        what)
    if not pages:
        refuse(f"{what} came back empty")
    found, total = set(), 0
    for page in pages:
        entries = agent_merge.field(page, "jobs", what)
        count = agent_merge.field(page, "total_count", what)
        if type(count) is not int or not isinstance(entries, list):
            refuse(f"{what} has no count or list")
        total = max(total, count)
        for entry in entries:
            job_id = agent_merge.field(entry, "id", "job")
            if type(job_id) is not int or agent_merge.field(entry, "run_id", "job") != run_id:
                refuse(f"job {job_id} is not a job of run {run_id}")
            found.add(job_id)
    if len(found) < total:
        raise agent_merge.Refused("checks", f"read {len(found)} of {total} jobs of run {run_id}: "
                                            f"a partial list is not judged")
    return bool(found)


def replaced_runs(suites, gate):
    """The runs a concurrency queue replaced: `cancelled` with no job, oldest first, never of the
    Quality Gate's workflow. With no push run, that workflow's id is unknown, so there are none."""
    if gate is None:
        return []
    return [run for run in sorted(suites.values(), key=lambda entry: entry["id"])
            if run["workflow_id"] != gate["workflow_id"] and run["status"] == "completed"
            and run["conclusion"] == "cancelled" and not has_jobs(run["id"])]


def ignored_note(replaced):
    """The part of the PASSED line that carries the ignored runs: empty when there are none."""
    if not replaced:
        return ""
    count = f"{len(replaced)} run{'s' if len(replaced) > 1 else ''} ignored"
    return (f" {count}, cancelled with no jobs, so that workflow may not have run on the tip: "
            f"{', '.join(run_label(run) for run in replaced)}.")


def read_tip(branch, head):
    """The reads of one poll: (check runs, Actions runs by check suite, statuses, push gate,
    replaced runs)."""
    checks = agent_merge.head_check_runs(head)
    # After the check runs: a run they name already exists, so this list holds it.
    suites = agent_merge.head_runs(head)
    for check in checks:
        check_progress(check, "check run")
        if agent_merge.field(check, "head_sha", "check run") != head:
            refuse(f"check run {check['name']} is not on {head[:12]}")
    for run in suites.values():
        check_progress(run, "Actions run")
        if agent_merge.field(run, "head_sha", "Actions run") != head:
            refuse(f"Actions run {run['id']} is not on {head[:12]}")
        if run["event"] == "push":
            text_of(run, "head_branch", "push run")
    states, gate = head_statuses(head), newest_push_gate(branch)
    return checks, suites, states, gate, replaced_runs(suites, gate)


def push_branch(run):
    """The branch of a push run, or None for any other run and for no run at all."""
    return run["head_branch"] if run is not None and run["event"] == "push" else None


def latest_per_branch(checks, suites):
    """The entries of `agent_merge.latest_per_check`, taken per push branch: a push entry of
    another branch never supersedes one of this branch, and every other entry keeps its key."""
    branches = {}
    for check in checks:
        run = suites.get(agent_merge.check_suite_id(check))
        branches.setdefault(push_branch(run), []).append(check)
    return [entry for group in branches.values()
            for entry in agent_merge.latest_per_check(group, suites)]


def run_label(run):
    return f"{run.get('name') or '?'} ({run['event']}) run {run['id']}"


def newest_runs(runs):
    """The Actions run each workflow, event, and push branch is judged on, under the rule of its
    check runs."""
    grouped = {}
    for run in sorted(runs, key=lambda entry: entry["id"]):
        key = (run["workflow_id"], run["event"], push_branch(run))
        grouped.setdefault(key, []).append(run)
    return [agent_merge.judged_entry(group) for group in grouped.values()]


def gate_reason(head, gate, checks, suites):
    """(what is missing, failed): why the push gate does not prove `head`; (None, False) when it
    does. Only a failed run is `failed`: anything else may still turn green."""
    if gate is None:
        return "no push run of the Quality Gate on the branch yet", False
    name = f"push gate run {gate['id']}"
    if gate["head_sha"] != head:
        return (f"stale: the newest {name} is on {gate['head_sha'][:12]}, not on the tip", False)
    if gate["status"] != "completed":
        return f"{name} is {gate['status']}", False
    if gate["conclusion"] in agent_merge.UNPROVEN:
        return f"{name} concluded {gate['conclusion']}, which proves nothing", False
    if gate["conclusion"] != "success":
        return f"{name} concluded {gate['conclusion']}", True
    if gate_job(gate, checks, suites) is not None:
        return None, False
    return f"{name} holds no successful {GATE_JOB} job", False


def gate_job(gate, checks, suites):
    """The successful gate job of the push gate run, or None when it has none."""
    # This run's own jobs, not the check's judged entry: a push of the same commit to another
    # branch has the same key, and a newer run there would hide the job of this one.
    jobs = [check for check in checks
            if agent_merge.check_suite_id(check) == gate["check_suite_id"]]
    for check in agent_merge.latest_per_check(jobs, suites):
        if (check["name"] == GATE_JOB and check["status"] == "completed"
                and check["conclusion"] == "success"):
            return check
    return None


def skipped_suite(job):
    """The notice of a policy suite skip on the gate job, or None: every page of the job's
    annotations, held to the count its output gives."""
    job_id = agent_merge.field(job, "id", "gate job")
    count = agent_merge.field(agent_merge.field(job, "output", "gate job"), "annotations_count",
                              "gate job output")
    if type(job_id) is not int or type(count) is not int:
        refuse("the gate job has no id or annotation count")
    what = f"the annotations of check run {job_id}"
    pages = agent_merge.json_pages(
        pr_wait.gh("api", "--paginate",
                   f"repos/{{owner}}/{{repo}}/check-runs/{job_id}/annotations?per_page=100"),
        what)
    if not pages:
        refuse(f"{what} came back empty")
    found = []
    for page in pages:
        if not isinstance(page, list):
            refuse(f"{what} is not a list")
        for entry in page:
            found.append((text_of(entry, "annotation_level", "annotation"),
                          text_of(entry, "message", "annotation")))
    if len(found) < count:
        raise agent_merge.Refused("checks", f"read {len(found)} of {count} annotations of check "
                                            f"run {job_id}: a partial list is not judged")
    return next((message for level, message in found
                 if level == "notice" and message.startswith(SKIP_NOTICE)), None)


def skipped_note(notice):
    """The part of the PASSED line that carries a skipped policy suite: empty without one."""
    if notice is None:
        return ""
    return (f" The policy suite was skipped, so this run is no proof that it ran: "
            f"{notice[len(SKIP_NOTICE):].strip()}")


def judge(head, checks, suites, states, gate, replaced):
    """(passed, pending, failed) names on the tip, the push gate's verdict included. A replaced
    run leaves before the runs are grouped: judged in its group, it would stand for an older run
    that did not pass."""
    groups = {"passed": [], "pending": [], "failed": []}
    for check in latest_per_branch(checks, suites):
        label = agent_merge.check_label(check, suites)
        if check["status"] != "completed":
            groups["pending"].append(label)
        elif check["conclusion"] in agent_merge.PASSING:
            groups["passed"].append(label)
        else:
            groups["failed"].append(label)
    for run in newest_runs(run for run in suites.values() if run not in replaced):
        if not agent_merge.passed(run):
            group = "pending" if run["status"] != "completed" else "failed"
            groups[group].append(run_label(run))
    for context, state in states.items():
        groups[STATUS_STATES[state]].append(context)
    reason, failed = gate_reason(head, gate, checks, suites)
    if reason:
        groups["failed" if failed else "pending"].append(reason)
    return groups["passed"], groups["pending"], groups["failed"]


def main(argv=None, sleep=time.sleep, clock=time.monotonic, now=time.time, rand=random.random):
    parser = pr_wait.Parser(description=__doc__.splitlines()[0])
    parser.add_argument("branch", type=branch_name, help="the branch whose tip to check")
    parser.add_argument("--timeout", type=pr_wait.bounded(0, pr_wait.MAX_TIMEOUT), default=0,
                        help=f"seconds to wait at most (default 0: read once, at most "
                             f"{pr_wait.MAX_TIMEOUT})")
    parser.add_argument("--interval", type=pr_wait.bounded(pr_wait.MIN_INTERVAL, None),
                        default=pr_wait.DEFAULT_INTERVAL,
                        help=f"seconds of the first wait between polls (default "
                             f"{pr_wait.DEFAULT_INTERVAL}, at least {pr_wait.MIN_INTERVAL}); it "
                             f"grows by half while nothing changes, up to {commands.POLL_MAX}")
    try:
        args = parser.parse_args(argv)
    except pr_wait.UsageError as error:
        print(f"Error: {error}", file=sys.stderr)
        parser.print_usage(sys.stderr)
        return 3

    deadline = clock() + args.timeout
    # pr_wait.gh, which agent_merge's reads call too, runs through this session.
    pr_wait.SESSION = commands.Gh(deadline=deadline, clock=clock, sleep=sleep, now=now,
                                  rand=rand)
    interval = commands.PollInterval(start=args.interval, rand=rand)
    first = None
    try:
        while True:
            head = tip_of(args.branch)
            first = first or head
            if head == first:
                checks, suites, states, gate, replaced = read_tip(args.branch, head)
                head = tip_of(args.branch)
            if head != first:
                print(f"HEAD MOVED: {args.branch} moved from {first} to {head} during the "
                      f"read; check the new tip.")
                return 2
            passed, pending, failed = judge(head, checks, suites, states, gate, replaced)
            if replaced:
                print(f"ignored, cancelled with no jobs: "
                      f"{', '.join(run_label(run) for run in replaced)}")
            line = pr_wait.summary(head, passed, pending, failed)
            print(line, flush=True)
            if failed:
                print(f"FAILED: {', '.join(failed)} on {head}.")
                return 1
            if not pending:
                notice = skipped_suite(gate_job(gate, checks, suites))
                print(f"PASSED: all {len(passed)} checks passed on {head}, the tip of "
                      f"{args.branch}; push gate run {gate['id']}: {gate.get('html_url')}."
                      f"{ignored_note(replaced)}{skipped_note(notice)}")
                return 0
            remaining = deadline - clock()
            if remaining <= 0:
                print(f"PENDING: {head}, the tip of {args.branch}, is not proven: "
                      f"{', '.join(pending)}.")
                return 2
            sleep(min(interval.after(line), remaining))
    except commands.RateLimited as error:
        print(error)
        return 4
    except (agent_merge.Refused, pr_wait.GhError, ValueError, KeyError, TypeError,
            AttributeError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    sys.exit(main())
