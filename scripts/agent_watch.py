#!/usr/bin/env python3
"""Wait for human feedback on pull requests (template ADR 0008).

Polls the given PRs until something happens that the agent must act on, prints one JSON line per
event (oldest first), and exits:

  review   a review was submitted (state APPROVED, CHANGES_REQUESTED, or COMMENTED)
  comment  a conversation comment was added
  merged   the PR was merged: the go for the next unit of work
  closed   the PR was closed without merging: stop and escalate
  timeout  --timeout elapsed with no event

Each event carries `next`, the step the agent-delivery skill prescribes. Activity by the agent
identity itself (the logged-in `gh` user), by any --ignore-author, still pending, or not after
--since is skipped. Pass the `at` of the last handled event as --since next time, so nothing is
missed or repeated. Inline review comments arrive with their review; read them with
`gh api repos/{owner}/{repo}/pulls/<n>/comments`.

The watch stays under the foreground limit of a shell call (about 180 s, agent-delivery
Section 9): --timeout defaults to 170 s and may not exceed it, the last sleep ends at the
deadline, and each `gh` call times out after 60 s, which exits 1 naming the call. A larger
--timeout is a usage error (exit 2): repeat the watch on a `timeout` event instead.

Every `gh` call goes through `scripts/lib/commands.py` (#1620): a rate limit is waited out while
the wait ends within --timeout, and otherwise ends the watch with exit 4 and the line
`RATE LIMITED: retry after <n> s`: run the same watch again then. The wait between polls starts
at --interval (default 20 s), grows by half after each poll whose pull requests read the same,
up to 120 s, returns to --interval on any change, and carries 20% of jitter either way.

Usage: scripts/agent_watch.py <pr> [<pr> ...] [--since ISO-8601] [--interval SECONDS]
                              [--timeout SECONDS (default 170)] [--once]
                              [--ignore-author LOGIN ...]
"""
import argparse
import json
import random
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lib import commands  # noqa: E402

MAX_TIMEOUT = 170  # seconds: under the ~180 s foreground limit of a shell call
GH_TIMEOUT = 60
PR_FIELDS = "number,state,mergedAt,closedAt,reviews,comments"
NEXT = {
    "CHANGES_REQUESTED": "Fix every finding, reply on each review thread, push, and request "
                         "review again.",
    "APPROVED": "Approved: keep watching for the merge, unless the delivery mode lets agents "
                "merge this PR.",
    "COMMENTED": "Answer the questions or apply the suggestions, then reply on each thread.",
    "comment": "Answer or act on the comment, then reply on the PR.",
    "merged": "Merged: start the next unit of work.",
    "closed": "Closed without merging: stop work on it and ask the maintainer.",
    "timeout": "No feedback yet: keep watching.",
}


WatchError = commands.GhError  # GitHub could not be read
SESSION = commands.Gh()  # the one `gh` of this process: main() gives it the watch's deadline


def gh(*args):
    return SESSION(*args, timeout=GH_TIMEOUT)


def seconds_up_to_cap(text):
    try:
        value = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{text!r} is not a number of seconds") from None
    if not 0 <= value <= MAX_TIMEOUT:
        raise argparse.ArgumentTypeError(
            f"{text} is outside 0 to {MAX_TIMEOUT} seconds, the cap under the foreground "
            "limit: repeat the watch on timeout instead")
    return value


def timestamp(value):
    moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if moment.tzinfo is None:
        raise ValueError(f"{value!r} has no time zone")
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def events_of(pr, since, ignored):
    number = pr["number"]
    events = []
    for item in pr["reviews"]:
        login = (item.get("author") or {}).get("login")
        when = item.get("submittedAt") or ""
        if login in ignored or item["state"] == "PENDING" or when <= since:
            continue
        events.append({"pr": number, "event": "review", "state": item["state"],
                       "author": login, "at": when, "body": item.get("body") or "",
                       "next": NEXT.get(item["state"], NEXT["COMMENTED"])})
    for item in pr["comments"]:
        login = (item.get("author") or {}).get("login")
        when = item.get("createdAt") or ""
        if login in ignored or when <= since:
            continue
        events.append({"pr": number, "event": "comment", "author": login, "at": when,
                       "body": item.get("body") or "", "next": NEXT["comment"]})
    # A finished PR is always reported: there is nothing left to wait for.
    if pr["state"] == "MERGED":
        events.append({"pr": number, "event": "merged", "at": pr["mergedAt"],
                       "next": NEXT["merged"]})
    elif pr["state"] == "CLOSED":
        events.append({"pr": number, "event": "closed", "at": pr["closedAt"],
                       "next": NEXT["closed"]})
    return events


def main(argv=None, rand=random.random):
    global SESSION
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("prs", nargs="+", help="pull request numbers")
    parser.add_argument("--since", help="report activity after this time (default: now)")
    parser.add_argument("--interval", type=float, default=commands.POLL_START,
                        help=f"seconds of the first wait between polls (default "
                             f"{commands.POLL_START}); it grows by half while nothing changes, "
                             f"up to {commands.POLL_MAX}")
    parser.add_argument("--timeout", type=seconds_up_to_cap, default=MAX_TIMEOUT,
                        help=f"give up after this many seconds (default and cap {MAX_TIMEOUT})")
    parser.add_argument("--once", action="store_true", help="poll once, print nothing if quiet")
    parser.add_argument("--ignore-author", action="append", default=[], metavar="LOGIN",
                        help="also skip activity by this login (for example a CI bot)")
    args = parser.parse_args(argv)
    try:
        since = timestamp(args.since) if args.since else timestamp(
            datetime.now(timezone.utc).isoformat())
    except ValueError as error:
        parser.error(f"--since must be an ISO-8601 time with a zone: {error}")

    deadline = time.monotonic() + args.timeout
    # time.monotonic and time.sleep are looked up per call, so a test's fake clock holds here.
    SESSION = commands.Gh(deadline=deadline, clock=lambda: time.monotonic(),
                          sleep=lambda seconds: time.sleep(seconds), rand=rand)
    interval = commands.PollInterval(start=args.interval, rand=rand)
    try:
        ignored = {gh("api", "user", "--jq", ".login").strip(), *args.ignore_author}
        while True:
            events, seen = [], []
            for number in args.prs:
                pr = json.loads(gh("pr", "view", number, "--json", PR_FIELDS))
                seen.append(json.dumps(pr, sort_keys=True))
                events += events_of(pr, since, ignored)
            if events or args.once:
                break
            left = deadline - time.monotonic()
            if left <= 0:
                events = [{"event": "timeout", "at": timestamp(
                    datetime.now(timezone.utc).isoformat()), "next": NEXT["timeout"]}]
                break
            time.sleep(min(interval.after(tuple(seen)), left))
    except commands.RateLimited as error:
        print(error)
        return 4
    except WatchError as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1

    for event in sorted(events, key=lambda e: e["at"]):
        print(json.dumps(event))
    return 0


if __name__ == "__main__":
    sys.exit(main())
