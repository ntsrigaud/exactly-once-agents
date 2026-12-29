#!/usr/bin/env python3
"""Test a pull request's merge with its base's current tip in CI, and report it (#1621, #1190).

`python3 scripts/verify_merge.py <pr> [--timeout N] [--interval N]` runs the Quality Gate on the
PR's merge with the current tip of its base, without a rebase: a ticket PR refused by gate
`current` of scripts/agent_merge.py only on the count of PRs merged since its merge base keeps
its head, its CI and its review. It runs in the foreground, bounded by --timeout (default 170 s,
at most 570), and calls `gh` only through scripts/lib/commands.py.

1. It reads the PR (`pulls/<pr>`), which must be open.
2. It refuses a PR that changes a path under `.github/`: a dispatched run runs the workflow file
   of the default branch, not the PR's, so it cannot test that change. It also refuses one whose
   merge changes a key of `.agents/config.json` that the Quality Gate reads (GATE_KEYS: its
   commands, coverage, timeouts and policy-suite globs). For the same reason it refuses a PR
   whose base tip differs from the default branch's tip in its `.github` tree or a GATE_KEYS
   key (a sprint branch that changed its CI), and one where that comparison cannot be made. A
   refusal names the rebase path, `python3 scripts/rebase_ticket.py <branch>`, and exits 1.
3. It waits until GitHub has recomputed the PR's merge ref, `refs/pull/<pr>/merge`, for the base
   branch's current tip: the PR reports a merge commit (`merge_commit_sha`) whose parents are
   that tip and the PR's head. Reading the PR asks GitHub to recompute it. A PR that conflicts
   with its base (`mergeable` false) exits 1, naming the rebase.
4. It dispatches `.github/workflows/ci.yml` on the default branch with the inputs `pr` and
   `merge_sha`, the merge it read (`return_run_details` gives the run id). The gate checks out
   the merge ref, fails when it is another commit than `merge_sha`, and records the merge, the
   head and the base in the run's summary. Until ci.yml with these inputs is on the default
   branch (the v0.36.0 release), GitHub refuses the dispatch, and the script says so and exits 2.
5. It waits for the run, polling `actions/runs/<id>` with commands.PollInterval: --interval
   (default 20 s) after the first poll, half again after each poll that saw no change, up to
   120 s. Then it reads the PR again, and prints the run id, the head and base SHAs tested, and
   the conclusion. It exits 0 only when the run succeeded, the PR's head is still the head the
   run tested, and the run's gate job records exactly one merge check notice, naming this PR,
   the merge, its head and its base, read as gate `current` reads it.

A wait the timeout ends prints the command that resumes it, `--run <id> --merge <sha>`: it
waits on that run without a new dispatch, and reads the head and the base from the merge
commit's parents. `--run` checks, before it waits, that the run is a workflow_dispatch run of
ci.yml whose name, set by ci.yml's `run-name` at dispatch, is `Merge check of PR #<pr> at
<sha>` (gate `current`'s MERGE_CHECK_NAME in scripts/agent_merge.py), and refuses any other
run, naming a fresh check (#1677). It then makes every refusal of a fresh check (step 2, and a
PR that conflicts with its base) before it waits, and on a passed run reads the same record of
step 5, so a resumed pass means what a fresh one means.

Exit codes:
  0  the run passed on the merge of the PR's current head with its base's tip
  1  the run failed or was cancelled, the PR conflicts with its base, or it was refused (it
     or its base changes .github/ or a gate key of .agents/config.json): rebase instead; or
     the run is not one named for this PR and merge, or does not record that merge: run a
     fresh check
  2  still pending when --timeout ran out (the resume command is printed), the head moved
     during the run, or the default branch's ci.yml takes no `pr` input yet
  3  usage error, or gh could not be read
  4  a rate limit outlasts --timeout (`RATE LIMITED: retry after <n> s`): run it again then
"""
import argparse
import base64
import json
import random
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lib import commands  # noqa: E402
import agent_merge  # noqa: E402  gate `current`'s reading of a merge check run

DEFAULT_TIMEOUT = 170
MAX_TIMEOUT = 570  # as scripts/pr_wait.py: one shell call stays under 10 minutes
DEFAULT_INTERVAL = 20
MIN_INTERVAL = 10
MERGE_POLL = 5  # seconds of the first wait for GitHub to recompute the merge ref
GH_TIMEOUT = 60
WORKFLOW = "ci.yml"
WORKFLOW_PATH = f".github/workflows/{WORKFLOW}"
CONFIG = ".agents/config.json"
# The keys of .agents/config.json that ci.yml reads: a test keeps them equal.
GATE_KEYS = ("lint_command", "test_command", "coverage_command", "coverage_threshold",
             "coverage_runs_tests", "ci_timeout_minutes", "ci_setup_timeout_minutes",
             "policy_skip_paths", "policy_test_paths")
SHA = re.compile(r"^[0-9a-f]{40}$")
# GitHub's answers to a dispatch the default branch's workflow does not take.
NOT_DISPATCHABLE = re.compile(r"Unexpected inputs|does not have 'workflow_dispatch'")
REPO = "repos/{owner}/{repo}"

GhError = commands.GhError
RateLimited = commands.RateLimited
SESSION = commands.Gh(etags=False)


class UsageError(Exception):
    """The arguments are outside the script's bounds."""


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise UsageError(message)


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
        raise argparse.ArgumentTypeError(f"{text!r} is not a number")
    return text


def sha(text):
    if not SHA.match(text):
        raise argparse.ArgumentTypeError(f"{text!r} is not a full commit SHA")
    return text


def api(*args):
    """One `gh api` call through the session: its output as JSON."""
    return json.loads(SESSION("api", *args, timeout=GH_TIMEOUT))


def read_pull(pr):
    found = api(f"{REPO}/pulls/{pr}")
    if found.get("state") != "open":
        raise GhError(f"PR #{pr} is {found.get('state')}, not open")
    return found


def changed_paths(pr):
    """Every path the PR changes, a renamed file by both its paths, from every page."""
    text = SESSION("api", "--paginate", f"{REPO}/pulls/{pr}/files?per_page=100",
                   timeout=GH_TIMEOUT)
    decoder, paths, index = json.JSONDecoder(), [], 0
    while index < len(text):
        if text[index].isspace():
            index += 1
            continue
        page, index = decoder.raw_decode(text, index)
        for entry in page:
            paths += [entry["filename"], *([entry["previous_filename"]]
                                           if entry.get("previous_filename") else [])]
    return paths


def config_at(commit):
    """The parsed .agents/config.json at `commit`, or None when it has none."""
    try:
        found = api(f"{REPO}/contents/{CONFIG}?ref={commit}")
    except RateLimited:
        raise
    except GhError as error:
        if "HTTP 404" in str(error):
            return None
        raise
    return json.loads(base64.b64decode(found["content"]))


def gate_keys_changed(merge, base):
    """The GATE_KEYS whose value differs between the base tip's config and the merge's."""
    before, after = config_at(base), config_at(merge)
    if before == after:
        return []
    before, after = before or {}, after or {}
    return [key for key in GATE_KEYS if before.get(key, ...) != after.get(key, ...)]


def github_tree(commit):
    """The sha of the `.github` tree at `commit`, or None when it has none."""
    root = api(f"{REPO}/git/commits/{commit}")["tree"]["sha"]
    entries = api(f"{REPO}/git/trees/{root}")["tree"]
    return next((entry["sha"] for entry in entries if entry["path"] == ".github"), None)


def default_tip():
    """(default branch, its tip)."""
    default = api(REPO)["default_branch"]
    return default, api(f"{REPO}/git/ref/heads/{default}")["object"]["sha"]


def base_differs(base, tip):
    """What a dispatched run, which uses the default branch's tip `tip`, would not test of the
    base tip `base`: `.github/` when its tree differs, and every GATE_KEYS key that differs."""
    if base == tip:
        return []
    differs = [".github/"] if github_tree(base) != github_tree(tip) else []
    return differs + gate_keys_changed(base, tip)


def merge_parents(merge):
    found = api(f"{REPO}/git/commits/{merge}")
    return [parent["sha"] for parent in found.get("parents") or []]


def rebase_line(branch):
    return f"Rebase instead: python3 scripts/rebase_ticket.py {branch}"


def github_refusal(pr, paths, branch):
    """The refusal of a PR that changes a path under .github/, else None."""
    outside = [path for path in paths if path.startswith(".github/")]
    if not outside:
        return None
    return (f"REFUSED: PR #{pr} changes {outside[0]}: a dispatched run uses the default branch's "
            f"workflow files, not the PR's, so it cannot test a change under .github/. "
            f"{rebase_line(branch)}")


def conflict_line(pr, found, branch):
    return (f"CONFLICT: PR #{pr} does not merge with its base {found['base']['ref']}. "
            f"{rebase_line(branch)}")


def merge_refusal(pr, found, paths, merge, base):
    """(refusal, default branch) for the merge `merge` of the PR into the base tip `base`: the
    refusal when the merge changes a GATE_KEYS key, or the base differs from the default
    branch's tip in .github/ or a GATE_KEYS key or cannot be compared with it, else None."""
    branch, name = found["head"]["ref"], found["base"]["ref"]
    if CONFIG in paths:
        keys = gate_keys_changed(merge, base)
        if keys:
            return (f"REFUSED: PR #{pr} changes {', '.join(keys)} in {CONFIG}, which the Quality "
                    f"Gate reads: a dispatched run cannot stand for that change. "
                    f"{rebase_line(branch)}"), None
    try:
        default, tip = default_tip()
        differs = base_differs(base, tip)
    except RateLimited:
        raise
    except (GhError, ValueError, KeyError, TypeError) as error:
        return (f"REFUSED: cannot compare the base {name} ({base}) with the default branch's tip "
                f"in .github/ and {CONFIG} ({error}), so a dispatched run cannot be shown to run "
                f"its gate. {rebase_line(branch)}"), None
    if differs:
        return (f"REFUSED: the base {name} ({base}) differs from the default branch {default} "
                f"({tip}) in {', '.join(differs)}: a dispatched run uses the default branch's "
                f"workflow and gate, not the base's. {rebase_line(branch)}"), default
    return None, default


def unrecorded(run_id, pr, merge, head, base):
    """None when run `run_id`'s gate job records exactly one merge check, of PR `pr`'s merge
    `merge` of `head` into `base`, read as gate `current` reads it (agent_merge.merge_record);
    else what the run records instead."""
    previous, agent_merge.SESSION = agent_merge.SESSION, SESSION
    try:
        record = agent_merge.merge_record(run_id, pr)
    except agent_merge.Refused as error:
        if isinstance(error.__context__, RateLimited):
            raise error.__context__
        if error.gate != "current":
            raise GhError(error.reason)
        return f"a run whose record does not stand ({error.reason})"
    finally:
        agent_merge.SESSION = previous
    if record is None:
        return f"a run that records no merge check of PR #{pr}"
    if record != (merge, head, base):
        return (f"a run that records the merge {record[0]} of head {record[1]} into base "
                f"{record[2]}, not {merge} of {head} into {base}")
    return None


def refused_run(pr, run_id, what):
    """The refusal of a run that does not stand for this PR's merge: it names a fresh check."""
    return (f"REFUSED: run {run_id} is {what}, so it does not test this merge of PR #{pr}. "
            f"Run a fresh check: python3 scripts/verify_merge.py {pr}")


def wait_for_merge(pr, found, deadline, clock, sleep, rand):
    """(merge, head, base) once GitHub's merge ref of `pr` is the merge of its head with its
    base's tip; "conflict" when it cannot merge; None when the deadline comes first."""
    interval = commands.PollInterval(start=MERGE_POLL, cap=DEFAULT_INTERVAL, rand=rand)
    while True:
        head, merge = found["head"]["sha"], found.get("merge_commit_sha")
        tip = api(f"{REPO}/git/ref/heads/{found['base']['ref']}")["object"]["sha"]
        if found.get("mergeable") is False:
            return "conflict"
        if found.get("mergeable") and merge and merge_parents(merge) == [tip, head]:
            return merge, head, tip
        remaining = deadline - clock()
        if remaining <= 0:
            return None
        sleep(min(interval.after((head, tip, found.get("mergeable"), merge)), remaining))
        found = read_pull(pr)


def dispatch(pr, merge, default):
    """Dispatch ci.yml on `default` for the merge check: the run id, or None when that branch's
    ci.yml takes no `pr` input yet."""
    try:
        answer = SESSION("api", "-X", "POST", f"{REPO}/actions/workflows/{WORKFLOW}/dispatches",
                         "-f", f"ref={default}", "-f", f"inputs[pr]={pr}",
                         "-f", f"inputs[merge_sha]={merge}", "-F", "return_run_details=true",
                         timeout=GH_TIMEOUT)
    except RateLimited:
        raise
    except GhError as error:
        if NOT_DISPATCHABLE.search(str(error)):
            return None
        raise
    run_id = json.loads(answer or "{}").get("workflow_run_id")
    if type(run_id) is not int:
        raise GhError(f"the dispatch of {WORKFLOW} returned no run id: {answer.strip()!r}")
    return run_id


def read_run(run_id):
    return api(f"{REPO}/actions/runs/{run_id}")


def unbound(found, pr, merge):
    """None when the run `found` is a workflow_dispatch run of ci.yml that ci.yml's `run-name`
    named, at dispatch, for PR `pr` and the merge `merge`, as gate `current` of
    scripts/agent_merge.py reads it (MERGE_CHECK_NAME); else what the run is instead."""
    if (found.get("event") != "workflow_dispatch"
            or str(found.get("path") or "").split("@")[0] != WORKFLOW_PATH):
        return (f"a {found.get('event')} run of {found.get('path')}, not a workflow_dispatch run "
                f"of {WORKFLOW_PATH}")
    name = agent_merge.MERGE_CHECK_NAME.format(pr, merge)
    if found.get("display_title") != name:
        return f"named {found.get('display_title')!r}, not {name!r}"
    return None


def main(argv=None, sleep=time.sleep, clock=time.monotonic, now=time.time, rand=random.random,
         run=None):
    global SESSION
    parser = Parser(description=__doc__.splitlines()[0])
    parser.add_argument("pr", type=number, help="pull request number")
    parser.add_argument("--timeout", type=bounded(1, MAX_TIMEOUT), default=DEFAULT_TIMEOUT,
                        help=f"seconds to wait at most (default {DEFAULT_TIMEOUT}, "
                             f"at most {MAX_TIMEOUT})")
    parser.add_argument("--interval", type=bounded(MIN_INTERVAL, None), default=DEFAULT_INTERVAL,
                        help=f"seconds of the first wait between polls of the run (default "
                             f"{DEFAULT_INTERVAL}, at least {MIN_INTERVAL}); it grows by half "
                             f"while nothing changes, up to {commands.POLL_MAX}")
    parser.add_argument("--run", type=number, metavar="RUN_ID",
                        help="wait on this run of an earlier dispatch instead of dispatching")
    parser.add_argument("--merge", type=sha, metavar="SHA",
                        help="the merge commit that run tests (with --run)")
    try:
        args = parser.parse_args(argv)
        if bool(args.run) != bool(args.merge):
            raise UsageError("--run and --merge go together")
        args.pr = str(int(args.pr))  # as ci.yml's run-name writes it
    except UsageError as error:
        print(f"Error: {error}", file=sys.stderr)
        parser.print_usage(sys.stderr)
        return 3

    deadline = clock() + args.timeout
    SESSION = commands.Gh(deadline=deadline, clock=clock, sleep=sleep, now=now, rand=rand,
                          run=run)
    try:
        found = read_pull(args.pr)
        branch = found["head"]["ref"]
        if args.run:
            run_id, merge = int(args.run), args.merge
            state = read_run(run_id)
            if problem := unbound(state, args.pr, merge):
                print(refused_run(args.pr, run_id, problem))
                return 1
            parents = merge_parents(merge)
            if len(parents) != 2:
                raise GhError(f"{merge} is not a merge commit")
            base, head = parents
            # The refusals of a fresh check, before the wait (#1677).
            paths = changed_paths(args.pr)
            refusal = github_refusal(args.pr, paths, branch)
            if refusal is None and found.get("mergeable") is False:
                refusal = conflict_line(args.pr, found, branch)
            if refusal is None:
                refusal, _ = merge_refusal(args.pr, found, paths, merge, base)
            if refusal:
                print(refusal)
                return 1
        else:
            paths = changed_paths(args.pr)
            if refusal := github_refusal(args.pr, paths, branch):
                print(refusal)
                return 1
            merged = wait_for_merge(args.pr, found, deadline, clock, sleep, rand)
            if merged == "conflict":
                print(conflict_line(args.pr, found, branch))
                return 1
            if merged is None:
                print(f"TIMEOUT: GitHub has not recomputed the merge of PR #{args.pr} with the "
                      f"tip of {found['base']['ref']} after {args.timeout} s; run it again.")
                return 2
            merge, head, base = merged
            refusal, default = merge_refusal(args.pr, found, paths, merge, base)
            if refusal:
                print(refusal)
                return 1
            print(f"MERGE: PR #{args.pr}: merge {merge} of head {head} into base {base} "
                  f"({found['base']['ref']})", flush=True)
            run_id = dispatch(args.pr, merge, default)
            if run_id is None:
                print(f"NOT AVAILABLE: {WORKFLOW_PATH} on the default branch {default} takes no "
                      f"`pr` input yet (it arrives with the release that ships it). "
                      f"{rebase_line(branch)}")
                return 2
        resume = f"python3 scripts/verify_merge.py {args.pr} --run {run_id} --merge {merge}"
        if not args.run:
            print(f"DISPATCHED: run {run_id}; resume the wait with: {resume}", flush=True)
        interval = commands.PollInterval(start=args.interval, rand=rand)
        if not args.run:
            state = read_run(run_id)
        while True:
            if problem := unbound(state, args.pr, merge):
                print(refused_run(args.pr, run_id, problem))
                return 1
            if state.get("status") == "completed":
                break
            line = f"run {run_id}: {state.get('status')}"
            print(line, flush=True)
            remaining = deadline - clock()
            if remaining <= 0:
                print(f"TIMEOUT: run {run_id} is still {state.get('status')} after "
                      f"{args.timeout} s; resume with: {resume}")
                return 2
            sleep(min(interval.after(line), remaining))
            state = read_run(run_id)
        conclusion = state.get("conclusion")
        current = read_pull(args.pr)["head"]["sha"]
        if current != head:
            print(f"HEAD MOVED: PR #{args.pr} moved from {head}, which run {run_id} tested, to "
                  f"{current}; run it again.")
            return 2
        if conclusion == "success" and (
                problem := unrecorded(run_id, args.pr, merge, head, base)):
            print(refused_run(args.pr, run_id, problem))
            return 1
        print(f"RESULT: run {run_id} head {head} base {base} conclusion {conclusion}")
        return 0 if conclusion == "success" else 1
    except RateLimited as error:
        print(error)
        return 4
    except (GhError, ValueError, KeyError, TypeError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    sys.exit(main())
