#!/usr/bin/env python3
"""Fast-forward the local sprint branch to its tip on origin before dispatching a ticket.

The Lead runs it in the main checkout before it starts each Implementer (`agent-delivery`
Section 7), so every ticket worktree starts from the sprint branch as merged on `origin`, not
from a stale local copy.

It fetches the checked-out sprint branch from `origin` and, when the local branch is an
ancestor of `origin/<branch>`, moves it there with `git reset --keep <origin tip>`. It never
runs `git merge` or `git pull`: a merge into a persistent branch is a local merge, which the
command policy denies (AGENTS.md: No Local Merges). The ancestor check makes the reset exactly a
fast-forward, and `--keep` refuses to touch a file with local changes. Branch names are those of
`scripts/lib/branches.py`.

It refuses, before changing anything:
- when the checkout is not on a sprint branch (`feat/sprint-<N>-<slug>`), including a
  detached HEAD;
- when tracked files have uncommitted changes, staged or not (untracked files are ignored);
- when the sprint branch does not exist on `origin`;
- when the local branch has commits that `origin/<branch>` lacks (ahead or diverged): those
  commits never went through a pull request.

Apart from the fetch, the fast-forward, and the ticket branch push below, it is read-only: it
never pushes the sprint branch and never changes any other branch.

With --issue <sprint-issue> it first runs `scripts/sprint_preflight.py` on that sprint issue
(approval, ticket sections, capacity, and the leftover check of `scripts/agents_clean.py
--check`) and refuses, before any fetch, when the preflight fails.
Without it, nothing is checked on GitHub.

A patch sprint, whose sprint issue has no `**Sprint branch**:` line (`agile-workflow` Section
3, Patch sprints), is dispatched from `dev` in its place (#1606): with --issue naming one, the
checkout must be on `dev`, which it fast-forwards as it does a sprint branch, and every check
below that reads the sprint branch reads `dev`. On any other branch it refuses before any other
check, changing nothing. Its ticket may also name a `<type>/<slug>` branch.

With --ticket <n> (it needs --issue) the Lead's dispatch refuses when the ticket's ownership
overlaps a sibling that is already started on `origin` (template ADR 0064): an open sibling whose
branch is on `origin`, unless that branch has a pull request into the sprint branch merged with
the branch's current remote head as its final head (#937); a failed `gh` call refuses. It then
creates the ticket branch on
`origin`, so the board shows the ticket In progress from the moment its Implementer starts (the
board sync derives In progress from a ticket branch that exists on `origin`). Before the
preflight it reads ticket <n> and refuses, changing nothing, when it is not a sub-issue of the
sprint, is closed, or its first line is not a `**Ticket branch**:` line naming a sprint ticket
branch (`<type>/ticket-<N>.<M>-<slug>`), or, when the checkout is on a sprint branch, names a
ticket of another sprint than that branch's `<N>` (#794): its branch would start from the wrong
sprint's tip. It also refuses, on a sprint branch, when that branch has a pull request into
the sprint branch merged with `Refs #<n>` (#1477): the next PR of a split ticket needs the next
lettered branch on the line (`agile-workflow` Section 2, A split ticket); a failed `gh` call
refuses too. After the fast-forward it pushes that branch at the
sprint tip with the explicit refspec `<sprint tip>:refs/heads/<branch>`, never forced, when the
branch is not on `origin`; when it exists, at any commit, it pushes nothing and says so. The
Implementer's later push fast-forwards it. Without --ticket nothing is pushed.

Exit codes: 0 fast-forwarded, or already up to date; 1 refused (the preflight failed, among
others), or git failed; 2 usage error.

Usage: scripts/sprint_sync.py [--issue <sprint-issue> [--ticket <ticket-issue>]]
"""
import argparse
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lib.branches import (  # noqa: E402
    SPRINT_BRANCH, SPRINT_ID, TICKET_SPRINT_ID, ticket_kind, ticket_line_branch,
)

REMOTE = "origin"
# The branch a patch sprint's tickets start from and merge into.
PATCH_BASE = "dev"


class SyncError(Exception):
    """The sync was refused, or git failed."""


def run(*command):
    try:
        return subprocess.run(command, capture_output=True, text=True, check=False)
    except OSError as error:
        raise SyncError(f"`{command[0]}` could not run: {error}")


def git(*args):
    result = run("git", *args)
    if result.returncode != 0:
        raise SyncError(f"`git {' '.join(args)}` failed: {result.stderr.strip()}")
    return result.stdout


def ref_sha(ref):
    """The commit `ref` names, or None when it does not exist."""
    result = run("git", "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}")
    return result.stdout.strip() if result.returncode == 0 else None


def is_ancestor(commit, ref):
    return run("git", "merge-base", "--is-ancestor", commit, ref).returncode == 0


def patch_sprint(sprint_number):
    """True when sprint issue `sprint_number` has no `**Sprint branch**:` line: a patch sprint,
    whose ticket PRs go into `dev` (`agile-workflow` Section 7, Patch sprints)."""
    from sprint_issues import SPRINT_LINE, GhError, gh_json, repository
    try:
        sprint = gh_json("api", f"repos/{repository()}/issues/{sprint_number}")
    except GhError as error:
        raise SyncError(f"sprint #{sprint_number}: {error}")
    return not SPRINT_LINE.search(sprint.get("body") or "")


def dispatch_base(patch=False):
    """The checked-out branch tickets start from, or None when the checkout is not on one:
    a sprint branch, or `dev` for a patch sprint."""
    current = git("branch", "--show-current").strip()
    if patch:
        return current if current == PATCH_BASE else None
    return current if SPRINT_BRANCH.match(current) else None


def checked_base(patch=False):
    """The branch `dispatch_base` names; refuse when there is none."""
    branch = dispatch_base(patch)
    if branch is not None:
        return branch
    shown = git("branch", "--show-current").strip() or "a detached HEAD"
    if patch:
        raise SyncError(f"the sprint is a patch sprint (no **Sprint branch**: line), whose "
                        f"tickets start from {PATCH_BASE}, but the checkout is on {shown}: "
                        f"switch to {PATCH_BASE} first")
    raise SyncError(f"{shown} is not a sprint branch (feat/sprint-<N>-<slug>); "
                    "switch to the sprint branch first")


def sprint_sync(patch=False):
    branch = checked_base(patch)
    if git("status", "--porcelain", "--untracked-files=no").strip():
        raise SyncError("the checkout has uncommitted changes to tracked files; "
                        "commit or set them aside")

    remote_ref = f"refs/remotes/{REMOTE}/{branch}"
    probe = run("git", "ls-remote", "--exit-code", "--heads", REMOTE, f"refs/heads/{branch}")
    if probe.returncode == 2:
        raise SyncError(f"{REMOTE}/{branch} does not exist")
    if probe.returncode != 0:
        raise SyncError(f"`git ls-remote {REMOTE}` failed: {probe.stderr.strip()}")
    git("fetch", "--quiet", REMOTE, f"+refs/heads/{branch}:{remote_ref}")

    local = ref_sha("HEAD")
    upstream = ref_sha(remote_ref)
    if upstream is None:
        raise SyncError(f"{REMOTE}/{branch} does not exist")
    if local == upstream:
        print(f"{branch} is up to date with {REMOTE}/{branch} ({local[:12]}).")
        return 0
    if not is_ancestor(local, upstream):
        ahead = git("rev-list", "--count", f"{upstream}..{local}").strip()
        raise SyncError(f"{branch} has {ahead} commit(s) that {REMOTE} lacks ({REMOTE}/{branch} is "
                        f"at {upstream[:12]}); they never went through a pull request. Move "
                        "them to a ticket branch, then reset the sprint branch by hand")

    # The ancestor check above makes this reset a fast-forward; --keep refuses to overwrite
    # a file with local changes.
    git("reset", "--keep", "--quiet", upstream)
    print(f"Fast-forwarded {branch} to {REMOTE}/{branch}: {local[:12]} -> {upstream[:12]}")
    return 0


def origin_head(name):
    """The commit branch `name` names on origin, or None when origin lacks it."""
    probe = run("git", "ls-remote", "--exit-code", "--heads", REMOTE, f"refs/heads/{name}")
    if probe.returncode != 0:
        return None
    return probe.stdout.split()[0] if probe.stdout.split() else None


def pulls_into(repo, branch, sprint, gh_json):
    """The pull requests from `branch` into `sprint`, in every state.

    Every page of the head's pull requests is read, and the `head` value is URL-encoded in the
    query (#979). `gh_json` raises GhError on a failed call.
    """
    head_query = quote(f"{repo.split('/')[0]}:{branch}", safe="")
    pages = gh_json("api", "--paginate", "--slurp",
                    f"repos/{repo}/pulls?state=all&head={head_query}&per_page=100")
    pulls = [pr for page in pages if isinstance(page, list) for pr in page]
    return [pr for pr in pulls if isinstance(pr, dict)
            and (pr.get("base") or {}).get("ref") == sprint]


def merged_at_head(repo, branch, sprint, head, gh_json):
    """True when `branch` has a PR into `sprint` merged with `head` as its final head.

    An open PR into the sprint branch means work in flight, so it answers False whatever else is
    merged. `pulls_into` reads them; the caller turns its GhError into a refusal.
    """
    into_sprint = pulls_into(repo, branch, sprint, gh_json)
    if any((pr.get("state") or "").lower() == "open" for pr in into_sprint):
        return False
    return any(pr.get("merged_at") and (pr.get("head") or {}).get("sha") == head
               for pr in into_sprint)


def ticket_dispatch_overlap(sprint_number, number, patch=False):
    """Refuse when `number` overlaps a started sibling ticket (template ADR 0064).

    A sibling is started while its issue is open and its branch is on origin, unless that branch
    has a PR into the checked-out sprint branch (`dev` for a patch sprint) merged with the
    branch's current remote head as its final head (template ADR 0064 Decision 3, amendment of
    2026-11-27): its issue stays open until the sprint PR merges, and only the maintainer
    deletes the merged branch (#937). A failed gh call refuses the dispatch.
    """
    import json
    from lib.owns import own_items, owns_problem  # noqa: E402
    from sprint_issues import (  # noqa: E402
        GhError, dispatch_overlap_problems, gh_json, load_shared_paths, repository,
    )
    config_path = Path(__file__).resolve().parents[1] / ".agents" / "config.json"
    try:
        config = json.loads(config_path.read_text())
    except (OSError, ValueError):
        config = {}
    repo = repository()
    base = f"repos/{repo}/issues"
    try:
        pages = gh_json("api", "--paginate", "--slurp", f"{base}/{sprint_number}/sub_issues")
        ticket = gh_json("api", f"{base}/{number}")
    except GhError as error:
        raise SyncError(f"#{number}: {error}")
    # Off the dispatch base no PR counts as merged into it, so every started sibling blocks.
    sprint = dispatch_base(patch)
    body = ticket.get("body") or ""
    problem = owns_problem(body)
    if problem:
        raise SyncError(f"#{number}: {problem}")
    items = own_items(body)
    shared = load_shared_paths(config)
    others = []
    for page in pages:
        for item in page:
            other = item.get("number")
            if other == number or (item.get("state") or "open").lower() != "open":
                continue
            try:
                other_ticket = gh_json("api", f"{base}/{other}")
            except GhError as error:
                raise SyncError(f"#{number}: reading sibling #{other}: {error}")
            other_body = other_ticket.get("body") or ""
            if ticket_kind(ticket_line_branch(other_body)) is None:
                continue
            branch = ticket_line_branch(other_body)
            head = origin_head(branch) if branch else None
            if head is None:
                continue
            if owns_problem(other_body):
                continue
            try:
                if sprint and merged_at_head(repo, branch, sprint, head, gh_json):
                    continue
            except GhError as error:
                raise SyncError(f"#{number}: judging whether sibling #{other} ({branch}) is "
                                f"merged: {error}")
            others.append((other, own_items(other_body)))
    errors, warnings = dispatch_overlap_problems(number, items, others, shared)
    for text in warnings:
        print(text, file=sys.stderr)
    if errors:
        raise SyncError(errors[0] if len(errors) == 1 else "; ".join(errors))


def ticket_branch_of(sprint_number, number, patch=False):
    """The branch ticket `number` names, after checking it is an open sub-issue of the sprint.

    A patch sprint's ticket may also name a `<type>/<slug>` branch (`scripts/lib/branches.py`).
    """
    # Imported here: without --ticket the sync needs neither gh nor sprint_issues.py.
    from sprint_issues import GhError, gh_json, repository
    try:
        base = f"repos/{repository()}/issues"
        pages = gh_json("api", "--paginate", "--slurp", f"{base}/{sprint_number}/sub_issues")
        listed = {item.get("number") for page in pages for item in page}
        if number not in listed:
            raise SyncError(f"#{number} is not a sub-issue of sprint #{sprint_number}: link it "
                            "with scripts/sprint_issues.py")
        ticket = gh_json("api", f"{base}/{number}")
    except GhError as error:
        raise SyncError(f"#{number}: {error}")
    if (ticket.get("state") or "open").lower() != "open":
        raise SyncError(f"#{number} is closed: dispatch only an open ticket")
    name = ticket_line_branch(ticket.get("body") or "")
    kind = ticket_kind(name) if name else None
    if kind != "sprint" and not (patch and kind == "patch"):
        forms = " or a patch ticket branch (`<type>/<slug>`)" if patch else ""
        raise SyncError(f"#{number}: the first line of its body is not a **Ticket branch**: line "
                        f"naming a sprint ticket branch (`<type>/ticket-<N>.<M>-<slug>`){forms}")
    if kind != "sprint":
        return name
    sprint = git("branch", "--show-current").strip()
    on_sprint = SPRINT_ID.match(sprint)
    ticket_sprint = TICKET_SPRINT_ID.match(name).group(1)
    if on_sprint and on_sprint.group(1) != ticket_sprint:
        raise SyncError(f"#{number} names {name}, a ticket of sprint {ticket_sprint}, but the "
                        f"checkout is on {sprint}, sprint {on_sprint.group(1)}: dispatch it from "
                        "its own sprint branch, or fix its **Ticket branch**: line")
    return name


def merged_refs_pull(sprint_number, number, name, patch=False):
    """Refuse when branch `name` already merged into the sprint branch as part of ticket `number`.

    A ticket delivered in more than one PR (`agile-workflow` Section 2, A split ticket) names
    the ticket with `Refs #<ticket>` in its earlier PRs. Once one of them merged from `name`,
    its next PR needs the next lettered branch on the issue's line: with the old line the push
    below finds the merged branch on origin, pushes nothing, and the next Implementer has no
    branch of its own (#1477). For a patch sprint the base is `dev`. Off the dispatch base
    nothing is checked: the sync refuses there.
    """
    from sprint_issues import GhError, gh_json, repository
    sprint = dispatch_base(patch)
    if sprint is None:
        return
    try:
        pulls = pulls_into(repository(), name, sprint, gh_json)
    except GhError as error:
        raise SyncError(f"#{number}: reading the pull requests of {name}: {error}")
    # The board sync's reading of a partial PR (components/project-sync, RELATED_REFERENCE).
    refs = re.compile(rf"\b(?:refs?|references|part of)\s*:?\s+#{number}\b", re.IGNORECASE)
    for pr in pulls:
        if pr.get("merged_at") and refs.search(pr.get("body") or ""):
            raise SyncError(
                f"#{number} names {name}, whose PR #{pr.get('number')} into {sprint} merged "
                f"with `Refs #{number}`: move the issue's **Ticket branch**: line to the next "
                f"lettered branch (`agile-workflow` Section 2, A split ticket), then run "
                f"`python3 scripts/sprint_sync.py --issue {sprint_number} --ticket {number}` "
                "again")


def push_ticket_branch(name):
    """Create `name` on origin at the sprint tip when it is not there; never force."""
    sprint = git("branch", "--show-current").strip()
    tip = ref_sha(f"refs/remotes/{REMOTE}/{sprint}")
    if tip is None:
        raise SyncError(f"{REMOTE}/{sprint} does not exist")
    probe = run("git", "ls-remote", "--exit-code", "--heads", REMOTE, f"refs/heads/{name}")
    if probe.returncode == 0:
        print(f"{REMOTE}/{name} already exists: nothing pushed.")
        return 0
    if probe.returncode != 2:
        raise SyncError(f"`git ls-remote {REMOTE}` failed: {probe.stderr.strip()}")
    git("push", "--quiet", REMOTE, f"{tip}:refs/heads/{name}")
    print(f"Pushed {name} to {REMOTE} at the tip of {sprint} ({tip[:12]}).")
    return 0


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
    parser.add_argument("--issue", type=issue_number, metavar="SPRINT_ISSUE",
                        help="run scripts/sprint_preflight.py on this sprint issue first")
    parser.add_argument("--ticket", type=issue_number, metavar="TICKET_ISSUE",
                        help="push this ticket's branch at the sprint tip when origin lacks it "
                             "(needs --issue)")
    args = parser.parse_args(argv)
    if args.ticket is not None and args.issue is None:
        parser.error("--ticket needs --issue <sprint-issue>")
    branch = None
    patch = False
    try:
        if args.issue is not None:
            patch = patch_sprint(args.issue)
            if patch:
                checked_base(patch)  # a patch ticket is refused off dev before any check
        if args.ticket is not None:
            branch = ticket_branch_of(args.issue, args.ticket, patch)
            merged_refs_pull(args.issue, args.ticket, branch, patch)
            ticket_dispatch_overlap(args.issue, args.ticket, patch)
    except SyncError as error:
        print(f"Error: {error}; nothing was synced or pushed", file=sys.stderr)
        return 1
    if args.issue is not None:
        # Imported here: without --issue the sync needs neither gh nor the preflight script.
        from sprint_preflight import preflight
        if preflight(args.issue) != 0:
            print(f"Error: the preflight of sprint #{args.issue} failed: the sprint branch was "
                  "not synced; fix the sprint before dispatching", file=sys.stderr)
            return 1
    try:
        status = sprint_sync(patch)
        if branch is not None:
            status = push_ticket_branch(branch)
        return status
    except SyncError as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
