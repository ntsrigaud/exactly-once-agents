#!/usr/bin/env python3
"""Wait, within a bound, for the checks of a pull request's current head (#299).

A Reviewer never approves while a check is pending (agent-delivery Section 3), and the command
policy denies it `sleep`, loops, and `gh run watch`. This helper is the one wait it may run:
`python3 scripts/pr_wait.py <pr> [--timeout N] [--interval N]`, read-only, bounded under the
10-minute limit of a shell call. The default timeout, 170 s, ends before the shell moves a call
past about 180 s to the background (agent-delivery Section 9, #585).

Each poll reads `gh pr view <pr> --json headRefOid,statusCheckRollup,mergeStateStatus` (the
check runs and the commit statuses of the head, and the PR's merge state) and prints one summary
line. A check run counts as passed when it
completed as SUCCESS, NEUTRAL, or SKIPPED (a skipped or neutral check blocks nothing); a commit
status when its state is SUCCESS. Any other completed conclusion (FAILURE, CANCELLED,
TIMED_OUT, ACTION_REQUIRED, ...) and a status in FAILURE or ERROR count as failed; everything
else is pending, and so is a head with no check reported yet.

The Quality Gate is the exception (template ADR 0055). While `Universal Quality Gate` has entries
on the head and every one of them is skipped or neutral, no gate ran, so it is pending and named
as such, not passed: on a PR whose `pull_request` run skips the gate, the push run that gates it
may not have started, or may never start. An entry of the gate that ran, whatever its result,
ends this rule, and the gate is judged as any check is.

A head with no gate entry at all may be one whose workflows have not registered yet: right after
a push, the first fast check can finish before the Quality Gate is listed (#577, seen on PR #595
after a rebase). So while the head's earliest check (its earliest `startedAt`, `createdAt`, or
`completedAt`) is less than GATE_GRACE seconds old by the local clock, a missing gate is pending
and named as such. The gate job `needs` the `CI Settings` job, so GitHub creates it only once
that job completes: the grace also counts from the latest completion of a `CI Settings` entry
when that is later (#629), and a poll between the two never passes a head whose first check is
already older than the grace. After the grace a head without the gate passes as any other: a
project may have no such job, and its waits cost at most the grace.

`--after-rerun <run id>`, given after `gh run rerun <run id>`, waits for that rerun: each poll
reads the run (`gh api repos/{owner}/{repo}/actions/runs/<id>`), which must belong to the PR's
head (otherwise exit 3), and the entries of that run that started (or, unstarted, completed)
before its current attempt's `run_started_at` are dropped, so the attempt the rerun replaces
neither passes nor fails the wait. Until the rollup holds an entry of the current attempt (one
not started yet counts), and while the run is still on its first attempt, the rerun is pending
and named as such.

A check is one job of one workflow for one event, and the newest run of that key wins (#541):
a check run is keyed by `(workflow, event, job)` and shown as `workflow / job (event)`, plus
`in run <id>` when it failed. A push run and a pull_request run on one commit are two checks,
so the success of one never hides a failure of the other, and each must pass. A re-run, or the
new run a reopened PR or an edited PR body starts on the same head, supersedes the older run
of its event. A skipped or neutral entry passes, but it proves nothing about the code, so it
never supersedes an entry of its key that did not pass: the newest entry that ran then judges
the check.

The rollup holds neither the workflow id nor the event, so the Actions run id in `detailsUrl`
is looked up in the head's runs, read once per head with `gh api --paginate` on
`actions/runs?head_sha=` and read again when a check names a run the last read did not hold. A
failed, malformed, or partial read is a `gh` error (exit 3), never a pass: a run needs an
integer id, check suite, and workflow, and a non-empty event. A check that still names a run
the list does not hold stays its own check, keyed by that run and shown as
`workflow / job (run <id>)`: it supersedes nothing, and nothing supersedes it but an attempt of
that run. A check run whose `detailsUrl` holds no Actions run (a third-party check) is keyed by
workflow name and name, a commit status by its context; both keep the latest entry of that key.

Within a key, the latest entry is the one with the latest `startedAt` (a commit status may
report `createdAt` instead), then the latest `completedAt`, then the highest job id in
`detailsUrl` (a re-run keeps its run id, so the run id would favour the older run), then the
later position in the rollup; an entry not started yet (a queued rerun, with no or a zero
`startedAt`) counts as the latest, an entry that finished without starting (a job cancelled
while queued) counts from its `completedAt`, and an entry not finished yet (no or a zero
`completedAt`) comes after every finished entry with the same start (#327).

Each `gh` call is bounded by GH_TIMEOUT seconds; a call that runs past it is a `gh` error
(exit 3), like any other failed read, rather than a poll the next one retries, so a hung `gh`
never stretches the wait past its bound unnoticed.

Every `gh` call goes through `scripts/lib/commands.py` (#1620): a rate limit is waited out while
the wait ends within --timeout, and otherwise ends the wait with exit 4 and the line
`RATE LIMITED: retry after <n> s`; a repeated REST read sends its stored ETag. The wait between
polls starts at --interval (default 20 s), grows by half after each poll whose summary line did
not change, up to 120 s, returns to --interval on any change, and carries 20% of jitter either
way, so agents waiting on one quota spread their reads.

A PR whose merge state (`mergeStateStatus`, read in the same call) is DIRTY conflicts with its
base: GitHub runs none of its pull_request checks, so a green rollup proves nothing and a
required check missing from it never comes. The wait then stops at once with exit 1 and a
`CONFLICT:` line naming the head (#1418). Any other merge state leaves the checks to judge.

Exit codes:
  0  every check passed on the head
  1  a check failed or was cancelled (named on the last line), or the PR conflicts with its
     base (merge state DIRTY); the wait stops at once
  2  still pending when --timeout ran out (the pending checks are named), or the head moved
     during the wait (both heads are named: review the new head)
  3  usage error, or gh could not be read (the runs of the head included)
  4  a rate limit outlasts --timeout (`RATE LIMITED: retry after <n> s`): run it again then
"""
import argparse
import json
import random
import re
import sys
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lib import commands  # noqa: E402

DEFAULT_TIMEOUT = 170
# The command policy denies a reviewer's wait outside MAX_TIMEOUT and MIN_INTERVAL from its own
# copy (_CHECK_WAIT_MAX_TIMEOUT, _CHECK_WAIT_MIN_INTERVAL in .agents/policy/policy.py), since it
# never reads this file; a test pins both copies equal, so change them together (#328).
MAX_TIMEOUT = 570
DEFAULT_INTERVAL = 20
MIN_INTERVAL = 10
FIELDS = "headRefOid,statusCheckRollup,mergeStateStatus"
DIRTY = "DIRTY"  # the merge state of a PR that conflicts with its base (#1418)
GH_TIMEOUT = 60
PASSED_CONCLUSIONS = {"SUCCESS", "NEUTRAL", "SKIPPED"}
UNPROVEN_CONCLUSIONS = {"NEUTRAL", "SKIPPED"}  # passed, but no proof the code passed
GATE_JOB = "Universal Quality Gate"  # a test keeps it equal to the job name in ci.yml
GATE_NOT_RUN = f"{GATE_JOB}: only skipped entries, no real run on this head yet"
GATE_GRACE = 90  # seconds after a head's earliest check that a missing gate stays pending
SETTINGS_JOB = "CI Settings"  # the job the gate `needs`; a test keeps it equal to ci.yml
GATE_MISSING = f"{GATE_JOB}: not reported on this head yet"
FAILED_STATES = {"FAILURE", "ERROR"}
ACTIONS_RUN = re.compile(r"^https?://[^/]+/[^/]+/[^/]+/actions/runs/(\d+)"
                         r"(?:/attempts/\d+)?(?:/job/(\d+))?(?:[/?#]|$)")


class UsageError(Exception):
    """The arguments are outside the helper's bounds."""


GhError = commands.GhError  # GitHub could not be read
RateLimited = commands.RateLimited  # a GhError: a rate limit outlasted the deadline
# The one `gh` of this process: main() gives it the wait's deadline and ETags, as tip_status.py
# does. A script that only imports this module (sprint_integrate.py) keeps plain calls that
# never wait: adopting the helper there is #967's (#1620 covers the three CI watchers).
SESSION = commands.Gh(etags=False)


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise UsageError(message)


def gh(*args):
    return SESSION(*args, timeout=GH_TIMEOUT)


def bounded(low, high):
    def parse(text):
        if not text.isdigit():
            raise argparse.ArgumentTypeError(f"{text!r} is not a whole number of seconds")
        value = int(text)
        if value < low or (high is not None and value > high):
            limit = f"{low} to {high}" if high is not None else f"at least {low}"
            raise argparse.ArgumentTypeError(f"{value} is outside {limit} seconds")
        return value
    return parse


def number(text):
    if not text.isdigit():
        raise argparse.ArgumentTypeError(f"{text!r} is not a pull request number")
    return text


NOT_STARTED = "0001-01-01T00:00:00Z"


def actions_run(check):
    """The Actions run id in a check run's `detailsUrl`, or None for a third-party check."""
    match = ACTIONS_RUN.match(check.get("detailsUrl") or "")
    return match.group(1) if match else None


def actions_job(check):
    """The job id in a check run's `detailsUrl`, or 0 when it holds none."""
    match = ACTIONS_RUN.match(check.get("detailsUrl") or "")
    return int(match.group(2)) if match and match.group(2) else 0


def head_runs(head):
    """The Actions runs of a head by run id, every page of them: a list shorter than GitHub's
    `total_count` is an error, because a check would then lose the run that supersedes it."""
    text = gh("api", "--paginate",
              f"repos/{{owner}}/{{repo}}/actions/runs?head_sha={head}&per_page=100")
    decoder, runs, total, index = json.JSONDecoder(), {}, None, 0
    while index < len(text):
        if text[index].isspace():
            index += 1
            continue
        page, index = decoder.raw_decode(text, index)
        total = max(total or 0, page["total_count"])
        for run in page["workflow_runs"]:
            if (any(type(run[key]) is not int for key in ("id", "check_suite_id", "workflow_id"))
                    or not isinstance(run["event"], str) or not run["event"]):
                raise GhError(f"a run of {head} lacks an id, check suite, workflow, or event")
            runs[str(run["id"])] = {"workflow_id": run["workflow_id"], "event": run["event"],
                                    "name": run.get("name")}
    if total is None:
        raise GhError(f"the runs of {head} came back empty")
    if len(runs) < total:
        raise GhError(f"read {len(runs)} of {total} runs of {head}: a partial list is not judged")
    return runs


def identity(check, runs):
    """A check run's (key, name, name when it failed): `(workflow, event, job)` through its run
    in `runs`; its own run and job when `runs` lacks that run; workflow and job outside Actions."""
    workflow, job = check.get("workflowName") or "", check.get("name") or "?"
    named = f"{workflow} / {job}" if workflow else job
    run_id = actions_run(check)
    if run_id is None:
        return ("check", workflow, job), named, named
    run = runs.get(run_id)
    if run is None:
        name = f"{named} (run {run_id})"
        return ("unknown run", run_id, job), name, name
    name = f"{run.get('name') or workflow} / {job} ({run['event']})"
    return ("job", run["workflow_id"], run["event"], job), name, f"{name} in run {run_id}"


def outcome(check):
    """Whether one rollup entry passed, failed, or is pending."""
    if check.get("__typename") == "StatusContext":
        state = check.get("state") or ""
        return "passed" if state == "SUCCESS" else "failed" if state in FAILED_STATES else "pending"
    if check.get("status") != "COMPLETED":
        return "pending"
    return "passed" if check.get("conclusion") in PASSED_CONCLUSIONS else "failed"


def judged_entry(entries):
    """The entry a check is judged on, from its (name, name when it failed, entry) oldest first:
    the newest one, unless an entry did not pass. A skipped or neutral entry is no proof the code
    passed, so it then gives way to the newest entry that ran."""
    if all(outcome(entry[2]) == "passed" for entry in entries):
        return entries[-1]
    return [entry for entry in entries
            if not (outcome(entry[2]) == "passed"
                    and entry[2].get("conclusion") in UNPROVEN_CONCLUSIONS)][-1]


def latest(checks, runs):
    """The entry each check in the rollup is judged on (judged_entry), in first-seen order, as
    (name, name when it failed, entry): keyed as identity says, or by context (commit status);
    ordered by start, then completion, then job id, then position, with an entry not started yet
    counting as the latest, one that finished without starting counting from its completion, and
    an entry not finished yet after every finished entry with the same start."""
    grouped = {}
    for position, check in enumerate(checks):
        if check.get("__typename") == "StatusContext":
            key = ("status", check.get("context") or "?")
            name = failed_name = key[1]
            started = check.get("startedAt") or check.get("createdAt") or ""
        else:
            key, name, failed_name = identity(check, runs)
            started = check.get("startedAt") or ""
        completed = check.get("completedAt") or ""
        if not completed or completed == NOT_STARTED:
            completed = "\uffff"  # still running: after every finished entry
        if not started or started == NOT_STARTED:
            started = completed  # finished unstarted: at its end; else after every timestamp
        order = (started, completed, actions_job(check), position)
        grouped.setdefault(key, []).append((order, (name, failed_name, check)))
    return [judged_entry([entry for _, entry in sorted(group, key=lambda item: item[0])])
            for group in grouped.values()]


def gate_not_run(checks):
    """Whether the rollup holds entries of the gate and none of them ran. Every entry counts, not
    the judged ones: a real run on this head is proof even with a newer skip of its key."""
    gates = [check for check in checks if check.get("name") == GATE_JOB]
    return bool(gates) and all(check.get("status") == "COMPLETED"
                               and check.get("conclusion") in UNPROVEN_CONCLUSIONS
                               for check in gates)


def epoch(stamp):
    """Epoch seconds of a rollup timestamp (`2026-11-05T02:13:55Z`); a malformed one raises
    ValueError, so it is an error (exit 3), never a guess."""
    if not isinstance(stamp, str):
        raise ValueError(f"{stamp!r} is not a timestamp")
    return datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()


def earliest_check(checks):
    """Epoch seconds of the earliest time any rollup entry reports, or None when none does."""
    stamps = [check.get(key) for check in checks
              for key in ("startedAt", "createdAt", "completedAt")]
    times = [epoch(stamp) for stamp in stamps if stamp and stamp != NOT_STARTED]
    return min(times) if times else None


def grace_start(checks):
    """Epoch seconds the missing-gate grace counts from: the head's earliest check, or the
    latest completion of a `CI Settings` entry when later, since the gate `needs: settings` and
    is created only once that job completes (#629). None when no entry reports a time."""
    start = earliest_check(checks)
    settings = [epoch(check["completedAt"]) for check in checks
                if check.get("name") == SETTINGS_JOB and check.get("status") == "COMPLETED"
                and check.get("completedAt") and check.get("completedAt") != NOT_STARTED]
    return max([start, *settings]) if start is not None or settings else None


def gate_missing(checks):
    """Whether the rollup holds no entry of the gate at all."""
    return not any(check.get("name") == GATE_JOB for check in checks)


def rerun_attempt(run_id, head):
    """The (attempt, start of that attempt) of Actions run `run_id`, which must be of `head`."""
    run = json.loads(gh("api", f"repos/{{owner}}/{{repo}}/actions/runs/{run_id}"))
    attempt, started, sha = run.get("run_attempt"), run.get("run_started_at"), run.get("head_sha")
    if type(attempt) is not int or not isinstance(sha, str) or not started:
        raise GhError(f"run {run_id} lacks an attempt, a start, or a head")
    if sha != head:
        raise GhError(f"run {run_id} is of head {sha}, not of the PR's head {head}")
    epoch(started)
    return attempt, started


def drop_replaced(checks, run_id, started):
    """The rollup without the entries of run `run_id` that began before its current attempt
    started at `started` (their `startedAt`, else their `completedAt`), and whether an entry of
    the current attempt is in it (one not started yet counts)."""
    kept, current = [], False
    for check in checks:
        if actions_run(check) == run_id:
            begun = next((check.get(key) for key in ("startedAt", "completedAt")
                          if check.get(key) and check.get(key) != NOT_STARTED), None)
            if begun is not None and epoch(begun) < epoch(started):
                continue
            current = True
        kept.append(check)
    return kept, current


def classify(checks, runs):
    """(passed, pending, failed) names of the rollup's check runs and commit statuses, each
    check judged on its latest entry (latest), and a gate that did not run (gate_not_run) as one
    pending entry."""
    groups = {"passed": [], "pending": [], "failed": []}
    not_run = gate_not_run(checks)
    for name, failed_name, check in latest(checks, runs):
        if not_run and check.get("name") == GATE_JOB:
            continue
        result = outcome(check)
        groups[result].append(failed_name if result == "failed" else name)
    if not_run:
        groups["pending"].append(GATE_NOT_RUN)
    return groups["passed"], groups["pending"], groups["failed"]


def summary(head, passed, pending, failed):
    line = f"head {head}: {len(passed)} passed, {len(pending)} pending, {len(failed)} failed"
    if failed:
        line += f"; failed: {', '.join(failed)}"
    if pending:
        line += f"; pending: {', '.join(pending)}"
    elif not passed and not failed:
        line += "; no checks reported yet"
    return line


def conflict_line(pr, head):
    """The last line for a PR whose merge state is DIRTY: it conflicts with its base, so GitHub
    runs none of its pull_request checks, and a required one among them never comes (#1418)."""
    return (f"CONFLICT: PR #{pr} at {head} conflicts with its base (merge state {DIRTY}): no "
            "pull_request check runs on it until the base is merged into its head, so the wait "
            "stops here.")


def main(argv=None, sleep=time.sleep, clock=time.monotonic, now=time.time, rand=random.random):
    global SESSION
    parser = Parser(description=__doc__.splitlines()[0])
    parser.add_argument("pr", type=number, help="pull request number")
    parser.add_argument("--timeout", type=bounded(1, MAX_TIMEOUT), default=DEFAULT_TIMEOUT,
                        help=f"seconds to wait at most (default {DEFAULT_TIMEOUT}, "
                             f"at most {MAX_TIMEOUT})")
    parser.add_argument("--interval", type=bounded(MIN_INTERVAL, None), default=DEFAULT_INTERVAL,
                        help=f"seconds of the first wait between polls (default "
                             f"{DEFAULT_INTERVAL}, at least {MIN_INTERVAL}); it grows by half "
                             f"while nothing changes, up to {commands.POLL_MAX}")
    parser.add_argument("--after-rerun", type=number, metavar="RUN_ID",
                        help="wait for the rerun of this Actions run requested on the head: "
                             "the attempt it replaces neither passes nor fails the wait")
    try:
        args = parser.parse_args(argv)
    except UsageError as error:
        print(f"Error: {error}", file=sys.stderr)
        parser.print_usage(sys.stderr)
        return 3

    deadline = clock() + args.timeout
    SESSION = commands.Gh(deadline=deadline, clock=clock, sleep=sleep, now=now, rand=rand)
    interval = commands.PollInterval(start=args.interval, rand=rand)
    first, runs = None, {}
    try:
        while True:
            pr = json.loads(gh("pr", "view", args.pr, "--json", FIELDS))
            head, checks = pr["headRefOid"], pr.get("statusCheckRollup") or []
            if first is None:
                first = head
            elif head != first:
                print(f"HEAD MOVED: PR #{args.pr} moved from {first} to {head} during the "
                      f"wait; review the new head.")
                return 2
            if pr.get("mergeStateStatus") == DIRTY:
                print(conflict_line(args.pr, head))
                return 1
            rerun_note = None
            if args.after_rerun:
                attempt, started = rerun_attempt(args.after_rerun, head)
                checks, current = drop_replaced(checks, args.after_rerun, started)
                if attempt < 2:
                    rerun_note = f"run {args.after_rerun}: still on attempt 1, no rerun yet"
                elif not current:
                    rerun_note = (f"run {args.after_rerun}: rerun attempt {attempt} not reported "
                                  f"on this head yet")
            if {actions_run(check) for check in checks} - {None} - runs.keys():
                runs = head_runs(head)  # new runs only: a head moved above ends the wait
            passed, pending, failed = classify(checks, runs)
            if rerun_note:
                pending.append(rerun_note)
            no_gate = bool(checks) and gate_missing(checks)
            oldest = grace_start(checks) if no_gate else None
            if no_gate and not failed and oldest is not None and now() - oldest < GATE_GRACE:
                pending.append(GATE_MISSING)
            line = summary(head, passed, pending, failed)
            print(line, flush=True)
            if failed:
                print(f"FAILED: {', '.join(failed)} on {head}.")
                return 1
            if checks and not pending:
                print(f"PASSED: all {len(passed)} checks passed on {head} (skipped and neutral "
                      f"count as passed, except for a gate that did not run)."
                      + (f" No {GATE_JOB} reported {GATE_GRACE} s after the head's first check "
                         f"or {SETTINGS_JOB}: the project may have no such job." if no_gate
                         else ""))
                return 0
            remaining = deadline - clock()
            if remaining <= 0:
                waiting = ", ".join(pending) or "no checks reported yet"
                print(f"TIMEOUT: still pending on {head} after {args.timeout} s: {waiting}.")
                return 2
            sleep(min(interval.after(line), remaining))
    except RateLimited as error:
        print(error)
        return 4
    except (GhError, ValueError, KeyError, TypeError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    sys.exit(main())
