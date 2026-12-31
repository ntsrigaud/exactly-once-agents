#!/usr/bin/env python3
"""Rebase a ticket branch onto its sprint branch, or onto dev, and push it with a lease.

Fetches `origin`, rebases the local ticket branch onto `origin/<sprint branch>`, and pushes only
that branch with `git push --force-with-lease=<branch>:<sha>`, where `<sha>` is the tip of
`origin/<branch>` that the fetch saw (empty when the branch is not on `origin` yet). The push is
refused if the branch moved on `origin` since that fetch.

The sprint branch comes from the ticket id: ticket `<N>.<M>` belongs to the one sprint branch
`feat/sprint-<N>-*` on `origin`. When none or several match, it stops; `--onto` names the sprint
branch instead. Branch names are those of `scripts/lib/branches.py`. It rebases with
`--no-update-refs`, so a `rebase.updateRefs` setting never moves other local branches.

A patch sprint ticket (#617): a `<type>/<slug>` branch (`ticket_kind` in
`scripts/lib/branches.py`) is a ticket branch when the `**Ticket branch**:` line of an open ticket
issue names it exactly and that issue is a sub-issue, in the same repository, of an open patch
sprint: an issue labelled `sprint` without a `**Sprint branch**:` line, whose ticket PRs go into
`dev` (`agile-workflow` Section 7, Patch sprints). It reads the issues with `gh api` and refuses
when gh cannot read them. Its base is `dev`; `--onto` names `dev` or a sprint branch instead.
Everything below holds for it with `origin/dev` (or the `--onto` branch) as the sprint branch: the
same lease, signing rules, `--resolved` and `--rewrite` proofs.

It refuses, before changing anything, and every refusal of a branch lists both accepted shapes:
- `--onto` a branch (`origin/<name>` is read as `<name>`) that is not a sprint branch of the ticket's own sprint `<N>`, unless the ticket is revived there (below);
- any branch that is not a ticket branch (`<type>/ticket-<N>.<M>-<slug>`, or a patch sprint
  ticket above): `main`, `dev`, sprint, prototype, changelog, and agent worktree branches among
  them, and a `<type>/<slug>` branch no open ticket under an open patch sprint names (the refusal
  says what is missing); a hotfix branch
  (`hotfix/X.Y.Z-<slug>`) or its back-merge branch (`chore/hotfix-X.Y.Z-into-dev`) is refused
  with the hotfix lane named: it is cut from a release tag or from `main` and is never rebased
  onto a sprint branch (template ADR 0043);
- a ticket branch that is missing both locally and on `origin`, or a local one that has
  diverged from `origin/<branch>`: each has commits the other lacks, so rebasing either tip
  would lose the other's;
- a checkout on the ticket branch, the one it rebases in place, with uncommitted changes to
  tracked files;
- a config (`--config`, default `.agents/config.json`) that cannot be read, or whose
  `rulesets` value is neither "available" nor "unavailable" (`rulesets_available` in
  `scripts/lib/branches.py`);
- when the repository's rules for the branch (`gh api repos/{owner}/{repo}/rules/branches/<b>`)
  cannot be read.

Which tip it rebases, and it prints which: the local branch when it contains
`origin/<branch>`, or `origin/<branch>` when there is no local branch or the local branch is
a strict ancestor of it. Every Implementer round works on `git switch --detach
origin/<branch>` and pushes `HEAD:refs/heads/<branch>` (template ADR 0067), so there is usually
no local branch; a local ref an older round left is stale by design: it holds nothing the remote
lacks, so nothing is lost. A missing or stale branch is rebased in a temporary detached
worktree, as for a branch another worktree holds (below), whether one holds it or not; no local
branch is created, and a stale one stays where it was.

Whether signed commits are required: with `"rulesets": "unavailable"` (a plan without
rulesets, #226) no rules are read, and `require_signed_commits: true` in the config requires
them; otherwise (absent or "available") the rules decide, through `required_signatures`.

On a rebase conflict it runs `git rebase --abort`, so the branch is unchanged, names the
conflicting files, and exits 3. When signed commits are required, only a good signature counts (`git log --format=%G?` shows `G`): for any rebased commit that is
unsigned, badly signed, signed with a revoked or expired key, of unknown validity, or whose
signature this machine cannot check (a missing key or `gpg.ssh.allowedSignersFile`), it says
which and does not push: the rebased branch stays local, and its old tip is printed. When
another worktree holds the branch, the local branch is unchanged instead, and the tip of the
rebased commits, which are not kept, is printed.

When another worktree has the ticket branch checked out, it rebases the local tip in a
temporary detached worktree (removed afterwards) and pushes that commit to the branch with the
same lease; the other worktree and the local branch stay as they were, so that worktree is
behind `origin/<branch>` until it fast-forwards. If removing the temporary worktree fails after
a conflict or another error, or git cannot run at all for that cleanup, it prints that failure
as a warning and keeps the first error and its exit code; the same holds for returning the
checkout to its branch. After a successful rebase, a failed removal is an error and nothing is
pushed.

A current local branch (it contains `origin/<branch>`) that no worktree holds is rebased in
place only from a checkout on that branch, as an Implementer's own worktree is. From a checkout
on any other branch or a detached HEAD, the Lead's on the sprint branch among them (#963), it is
rebased in a temporary detached worktree too, and the local branch ref is then moved to the
rebased tip (only from the tip it read): that checkout never switches branches.

It never pushes without a lease, never pushes any other branch, and returns the checkout it ran
from to the branch it was on.

Before it pushes a rebase, it prints a `Patch:` line (#963): `identical` when the rebased tip
carries the same change as the tip it rebased (`origin/<branch>`, or the local branch when there
is no remote one), compared with `scripts/lib/patch_identity.py` as the merge helper's
identical-patch rule does (template ADR 0014); `changed` when a clean rebase still changed a line
of the patch, its context included; `empty` when neither tip changes anything against the sprint
branch, so there is no patch to compare and no approval carries over; `not checked` when git
failed for the comparison. So the Lead
can run a conflict-free rebase itself, with no agent session, and see that the patch is
unchanged; a conflict (exit 3) pushes nothing and goes to an Implementer (`agent-delivery`
Sections 7 and 8).

A revived ticket (#461): a ticket parked in sprint `<N>` and taken up again in a later sprint
keeps its branch name. `--onto <sprint branch>` of another sprint accepts it, for a rebase and
for `--resolved`, only when the sprint issue that owns that sprint branch (the issue labelled
`sprint` whose `**Sprint branch**:` line names it, as `sprint_issues.py` and the board sync read
it; exactly one) has a sub-issue whose `**Ticket branch**:` line names the ticket branch, or,
for a later lettered branch of a split ticket (`ticket-36.1b-<slug>`, #512), a branch of the
same ticket number without that letter or with an earlier one (`ticket-36.1-<slug>`). Both
issues must be open, and the sub-issue must be in the sprint issue's repository. A ticket is
revived from an earlier sprint into a later one only: `--onto` a sprint whose id comes before
the ticket's is refused before any gh call. It reads the issues with `gh api`, like the rules,
and refuses when gh cannot read them. Otherwise the refusal says to move the ticket issue under
that sprint issue (`scripts/sprint_issues.py <sprint-issue> <ticket-issue> --move --apply`), or
to rename the branch for the new sprint, which needs a new PR.

`--resolved <expected-remote-sha>` pushes a rebase done by hand after a conflict: it rebases
nothing, and pushes the commit the checkout it runs in is on (the ticket branch, or a detached
HEAD) with `git push --force-with-lease=<branch>:<expected-remote-sha>`, the reviewed remote tip
the caller names. It refuses, before pushing, unless:
- the checkout is on the ticket branch or detached, with no uncommitted changes to tracked
  files and no rebase, merge, or cherry-pick in progress;
- `origin/<branch>` is `<expected-remote-sha>` after the fetch;
- that commit contains the current `origin/<sprint branch>` tip;
- its commits after that sprint tip match the remote's ticket commits since their merge base
  with the sprint branch, by a direct comparison of their subjects: the same number, the same
  subjects, in the same order (`git range-diff` is not used: it also compares the patches,
  which a resolved conflict changes by design);
- the signing rules above hold for those commits.

`--rewrite --reviewed <reviewed-remote-sha>` pushes a rewrite of the reviewed history (#463,
template ADR 0047): commits reordered, split, combined, or reworded so that each one builds,
with the code the reviewer approved left exactly as it was. It rebases nothing, and pushes the
commit the checkout is on (the ticket branch, or a detached HEAD) with
`git push --force-with-lease=<branch>:<reviewed-remote-sha>`. It refuses, before pushing, and
names the cause:
- a branch that is not a ticket branch, a hotfix lane branch among them (above);
- a checkout on another branch, with uncommitted changes to tracked files, or with a rebase,
  merge, or cherry-pick in progress;
- `origin/<branch>` that is not `<reviewed-remote-sha>` after the fetch: the remote moved;
- a merge base with `origin/<sprint branch>` that is not the reviewed head's: a rewrite keeps
  the base, and a rebase is a separate run without `--rewrite`;
- a tree that is not the reviewed head's: the two tree ids are compared directly (#496), so no
  diff setting such as `diff.ignoreSubmodules` can hide a change; the refusal lists the
  differing paths;
- a commit since that merge base that fails a check of `scripts/pr_checks.py --local`, read
  from the same config: a subject longer than `commit_subject_max`, a scope that repeats its
  type or is not in `git_scopes`, an AI co-author trailer or "Generated with" line, or an AI
  author or committer. As in `pr_checks.py`, a merge commit's subject is not checked (git
  writes it, `Merge ...`), while its message, author, and committer are, like any commit's;
- the signing rules above, for those commits, merge commits included.
The same tree on the same merge base is the same patch against the base, so the merge helper's
identical-patch rule (template ADR 0014) carries an approval of the reviewed head over to the
pushed one; the helper writes no record of its own.

Exit codes: 0 rebased and pushed, or already up to date; 1 refused, or git or gh failed;
2 usage error; 3 rebase conflict (aborted, branch unchanged).

Usage: scripts/rebase_ticket.py <ticket-branch> [--onto <sprint-branch or dev>] [--config PATH]
       scripts/rebase_ticket.py <ticket-branch> --resolved <expected-remote-sha> [--onto ...]
       scripts/rebase_ticket.py <ticket-branch> --rewrite --reviewed <reviewed-sha> [--onto ...]
"""
import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lib.branches import (  # noqa: E402
    BACK_MERGE_BRANCH, HOTFIX_BRANCH, SPRINT_BRANCH, SPRINT_ID, TICKET_ID, TICKET_SHAPES,
    TICKET_SPRINT_ID, rulesets_available, sprint_prefix, ticket_kind, ticket_line_branch)
from lib.patch_identity import GitError, patch_id, same_patch  # noqa: E402
import pr_checks  # noqa: E402

REMOTE = "origin"
# The branch line of a sprint issue (`agile-workflow` Section 3); a ticket issue's is
# lib.branches.ticket_line_branch.
SPRINT_LINE = re.compile(r"^\*\*Sprint branch\*\*:\s*`([^`]+)`", re.MULTILINE)
# A sprint id: a number with an optional letter (sprint 2b comes between 2 and 3).
SPRINT_ORDER = re.compile(r"^(\d+)([a-z]?)$")
DEFAULT_CONFIG = Path(__file__).resolve().parent.parent / ".agents" / "config.json"
# Why a commit is not pushed when signatures are required, by its `git log --format=%G?` code.
# Only `G`, a good signature, is accepted.
SIGNATURE_PROBLEMS = {
    "N": "unsigned",
    "B": "bad signature",
    "R": "signed with a revoked key",
    "X": "signature expired",
    "Y": "signed with an expired key",
    "U": "good signature of unknown validity (the key is not trusted)",
    "E": "signature could not be checked on this machine (a missing key, or no "
         "gpg.ssh.allowedSignersFile for SSH signatures); it was not verified",
}


class RebaseError(Exception):
    """The rebase was refused, or git or gh failed."""


class Conflict(Exception):
    """The rebase stopped on a conflict and was aborted."""


def run(*command, cwd=None):
    try:
        return subprocess.run(command, capture_output=True, text=True, check=False, cwd=cwd)
    except OSError as error:
        raise RebaseError(f"`{command[0]}` could not run: {error}")


def git(*args, cwd=None):
    result = run("git", *args, cwd=cwd)
    if result.returncode != 0:
        raise RebaseError(f"`git {' '.join(args)}` failed: {result.stderr.strip()}")
    return result.stdout


def ref_sha(ref):
    """The commit `ref` names, or None when it does not exist."""
    result = run("git", "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}")
    return result.stdout.strip() if result.returncode == 0 else None


def is_ancestor(commit, ref):
    return run("git", "merge-base", "--is-ancestor", commit, ref).returncode == 0


def remote_sprint_branches(prefix):
    root = f"refs/remotes/{REMOTE}/"
    refs = git("for-each-ref", "--format=%(refname)", root).split()
    return sorted(ref.removeprefix(root) for ref in refs
                  if ref.removeprefix(root).startswith(prefix))


def signature_problem(code):
    """Why a commit with `%G?` `code` cannot be pushed under required signatures, or None."""
    if code == "G":
        return None
    return SIGNATURE_PROBLEMS.get(code, f"unrecognized signature status {code!r}")


def has_signature(sha):
    """Whether commit `sha` carries a signature header, verified or not."""
    header = git("cat-file", "commit", sha).partition("\n\n")[0]
    return any(line.startswith(("gpgsig ", "gpgsig-sha256 ")) for line in header.splitlines())


def signature_code(sha, code):
    """The `%G?` code of `sha`, with E for a signed commit that git shows as N.

    Without `gpg.ssh.allowedSignersFile`, git cannot check an SSH signature and shows the
    commit as N, like an unsigned one.
    """
    return "E" if code == "N" and has_signature(sha) else code


def signature_problems(upstream, new):
    """Why each commit of `upstream..new` cannot be pushed under required signatures."""
    problems = []
    for line in git("log", "--format=%H %G?", f"{upstream}..{new}").splitlines():
        sha, _, code = line.partition(" ")
        problem = signature_problem(signature_code(sha, code.strip()))
        if problem:
            problems.append(f"{sha[:12]}: {problem}")
    return problems


def gh_list(path, what):
    """Every item of the paginated JSON array at `gh api <path>`; fails closed."""
    result = run("gh", "api", path, "--paginate")
    if result.returncode != 0:
        raise RebaseError(f"{what} could not be read: {result.stderr.strip()}")
    decoder, text, index, items = json.JSONDecoder(), result.stdout, 0, []
    while index < len(text):
        if text[index].isspace():
            index += 1
            continue
        try:
            page, index = decoder.raw_decode(text, index)
        except json.JSONDecodeError as error:
            raise RebaseError(f"{what} are malformed JSON: {error}")
        if not isinstance(page, list):
            raise RebaseError(f"{what} are not a JSON array")
        items.extend(page)
    return items


def branch_named(body, line):
    found = line.search(body if isinstance(body, str) else "")
    return found.group(1) if found else None


def sprint_order(sprint_id):
    """A sort key for a sprint id `<N>` or `<N><letter>`."""
    number, letter = SPRINT_ORDER.match(sprint_id).groups()
    return int(number), letter


def names_ticket(named, branch):
    """Whether a `**Ticket branch**:` line naming `named` stands for `branch`.

    It does when it names `branch` itself, or when `branch` is a later lettered branch of the
    same ticket (#487, #512): the line names `<N>.<M>` or an earlier letter, `branch` is
    `<N>.<M><letter>`, whatever their types and slugs. The issue of a split ticket keeps the
    line of its first branch.
    """
    if named == branch:
        return True
    ours, theirs = TICKET_ID.match(branch), TICKET_ID.match(named or "")
    return bool(ours and theirs and ours.group(1) == theirs.group(1)
                and ours.group(2) and theirs.group(2) < ours.group(2))


def revival_link(branch, onto):
    """(ticket issue, sprint issue) that revive `branch` in the sprint of `onto`, or a reason.

    The sprint issue is the one issue labelled `sprint` whose `**Sprint branch**:` line names
    `onto`; the ticket issue is its sub-issue whose `**Ticket branch**:` line names `branch`,
    or the ticket `branch` is a later lettered branch of (names_ticket).
    Returns (None, reason) when there is no such link; raises RebaseError when gh cannot read
    the issues.
    """
    issues = gh_list("repos/{owner}/{repo}/issues?labels=sprint&state=all&per_page=100",
                     "the sprint issues")
    owners = sorted(issue["number"] for issue in issues
                    if isinstance(issue, dict) and "pull_request" not in issue
                    and branch_named(issue.get("body"), SPRINT_LINE) == onto)
    if not owners:
        return None, f"no sprint issue has a **Sprint branch**: line naming {onto}"
    if len(owners) > 1:
        return None, (f"several sprint issues name {onto}: "
                      f"{', '.join(f'#{n}' for n in owners)}")
    sprint = owners[0]
    owner = next(issue for issue in issues
                 if isinstance(issue, dict) and issue.get("number") == sprint)
    if owner.get("state") != "open":
        return None, f"the sprint issue #{sprint} is closed"
    subs = gh_list(f"repos/{{owner}}/{{repo}}/issues/{sprint}/sub_issues?per_page=100",
                   f"the sub-issues of #{sprint}")
    tickets = sorted((issue for issue in subs if isinstance(issue, dict)
                      and names_ticket(ticket_line_branch(issue.get("body")), branch)),
                     key=lambda issue: issue.get("number", 0))
    if not tickets:
        lettered = TICKET_ID.match(branch)
        earlier = ""
        if lettered and lettered.group(2):  # names_ticket also accepts these ids (#529)
            ticket, letter = lettered.groups()
            ids = [ticket] + [ticket + chr(c) for c in range(ord("a"), ord(letter))]
            listed = ids[0] if len(ids) == 1 else (
                f"{', '.join(ids[:-1])}{',' if len(ids) > 2 else ''} or {ids[-1]}")
            earlier = f", or a branch of ticket {listed}"
        return None, (f"no sub-issue of the sprint issue #{sprint} has a **Ticket branch**: "
                      f"line naming {branch}{earlier}")
    reasons = []
    for ticket in tickets:
        if not owner.get("repository_url") or (
                ticket.get("repository_url") != owner["repository_url"]):
            reasons.append(f"the sub-issue #{ticket.get('number')} of #{sprint} is in another "
                           "repository")
        elif ticket.get("state") != "open":
            reasons.append(f"the ticket issue #{ticket['number']} is closed")
        else:
            return (ticket["number"], sprint), None
    return None, "; ".join(reasons)


def patch_link(branch):
    """(ticket issue, patch sprint issue) that make `branch` a patch sprint ticket, or a reason.

    The patch sprint is an open issue labelled `sprint` without a `**Sprint branch**:` line; the
    ticket is its open sub-issue, in the same repository, whose `**Ticket branch**:` line names
    `branch` exactly. Returns (None, reason) when there is none; raises RebaseError when gh
    cannot read the issues.
    """
    issues = gh_list("repos/{owner}/{repo}/issues?labels=sprint&state=open&per_page=100",
                     "the sprint issues")
    patches = sorted((issue for issue in issues
                      if isinstance(issue, dict) and "pull_request" not in issue
                      and issue.get("state") == "open"
                      and branch_named(issue.get("body"), SPRINT_LINE) is None),
                     key=lambda issue: issue.get("number", 0))
    if not patches:
        return None, ("no open patch sprint issue (labelled sprint, without a **Sprint branch**: "
                      "line) exists")
    reasons = []
    for sprint in patches:
        subs = gh_list(f"repos/{{owner}}/{{repo}}/issues/{sprint['number']}/sub_issues"
                       "?per_page=100", f"the sub-issues of #{sprint['number']}")
        for ticket in sorted((issue for issue in subs if isinstance(issue, dict)
                              and ticket_line_branch(issue.get("body")) == branch),
                             key=lambda issue: issue.get("number", 0)):
            if not sprint.get("repository_url") or (
                    ticket.get("repository_url") != sprint["repository_url"]):
                reasons.append(f"the sub-issue #{ticket.get('number')} of #{sprint['number']} "
                               "is in another repository")
            elif ticket.get("state") != "open":
                reasons.append(f"the ticket issue #{ticket.get('number')} is closed")
            else:
                return (ticket["number"], sprint["number"]), None
    if reasons:
        return None, "; ".join(reasons)
    listed = ", ".join(f"#{sprint['number']}" for sprint in patches)
    return None, (f"no sub-issue of the open patch sprint issue {listed} has a **Ticket branch**: "
                  f"line naming {branch}")


def patch_base(branch, onto):
    """The branch on `origin` to rebase the patch sprint ticket `branch` onto: dev, or `onto`."""
    link, reason = patch_link(branch)
    if link is None:
        raise RebaseError(f"{branch} is not a ticket branch: {reason}. It takes only "
                          f"{TICKET_SHAPES}")
    print(f"{branch} is a patch sprint ticket: its ticket issue #{link[0]} is a sub-issue of the "
          f"patch sprint issue #{link[1]}.")
    base = "dev" if onto is None else onto.removeprefix(f"{REMOTE}/")
    if base != "dev" and not SPRINT_BRANCH.match(base):
        raise RebaseError(f"--onto {base} is neither dev nor a sprint branch: a patch sprint "
                          "ticket's PR goes into dev")
    if ref_sha(f"refs/remotes/{REMOTE}/{base}") is None:
        raise RebaseError(f"{REMOTE}/{base} does not exist")
    return base


def sprint_branch(branch, onto):
    """The sprint branch on `origin` to rebase `branch` onto."""
    prefix = sprint_prefix(branch)
    if onto is not None:
        onto = onto.removeprefix(f"{REMOTE}/")
        if not SPRINT_BRANCH.match(onto):
            raise RebaseError(f"--onto {onto} is not a sprint branch (feat/sprint-<N>-<slug>)")
        if ref_sha(f"refs/remotes/{REMOTE}/{onto}") is None:
            raise RebaseError(f"{REMOTE}/{onto} does not exist")
        if not onto.startswith(prefix):
            ticket_id = TICKET_SPRINT_ID.match(branch).group(1)
            onto_id = SPRINT_ID.match(onto).group(1)
            if sprint_order(onto_id) < sprint_order(ticket_id):
                raise RebaseError(
                    f"--onto {onto} is a branch of the earlier sprint {onto_id}: a ticket of "
                    f"sprint {ticket_id} is revived in a later sprint only, never in an earlier "
                    "one")
            link, reason = revival_link(branch, onto)
            if link is None:
                raise RebaseError(
                    f"--onto {onto} is not a branch of the sprint {branch} belongs to "
                    f"({prefix}<slug>), and {branch} is not revived in it: {reason}. To rebase it "
                    f"there, link the open ticket issue, whose **Ticket branch**: line names "
                    f"{branch}, to the open sprint issue of {onto}, moving it from its old "
                    "sprint issue (`scripts/sprint_issues.py <sprint-issue> <ticket-issue> "
                    "--move --apply`, the Lead), or rename the branch for the new sprint; a rename needs a new "
                    "PR, since a PR's head branch cannot change")
            print(f"{branch} is revived in {onto}: its ticket issue #{link[0]} is a sub-issue "
                  f"of the sprint issue #{link[1]}.")
        return onto
    matches = remote_sprint_branches(prefix)
    if not matches:
        raise RebaseError(f"no sprint branch {prefix}* on {REMOTE} for {branch}; "
                          "name one with --onto")
    if len(matches) > 1:
        raise RebaseError(f"several sprint branches match {prefix}* on {REMOTE}: "
                          f"{', '.join(matches)}; name one with --onto")
    return matches[0]


def checkouts():
    """{branch: worktree path} for every worktree on a branch."""
    found, path = {}, None
    for line in git("worktree", "list", "--porcelain").splitlines():
        key, _, value = line.partition(" ")
        if key == "worktree":
            path = os.path.realpath(value)
        elif key == "branch":
            found[value.removeprefix("refs/heads/")] = path
    return found


def signatures_required(branch):
    """Whether a rule on `branch` requires signed commits; fails closed when unreadable."""
    rules = gh_list(f"repos/{{owner}}/{{repo}}/rules/branches/{branch}",
                    f"the rules for {branch}")
    return any(isinstance(rule, dict) and rule.get("type") == "required_signatures"
               for rule in rules)


def signing_policy(path):
    """Read the config at `path`: whether the rules decide on signatures, and the config's say.

    Returns (rules_decide, config_requires). Raises RebaseError for a config that cannot be
    read or an unknown `rulesets` value, before anything changes.
    """
    try:
        config = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise RebaseError(f"the config {path} could not be read: {error}")
    if not isinstance(config, dict):
        raise RebaseError(f"the config {path} is not a JSON object")
    try:
        available = rulesets_available(config)
    except ValueError as error:
        raise RebaseError(str(error))
    return available, config.get("require_signed_commits") is True


def rebase(branch, upstream, current, cwd=None):
    """Rebase `branch` onto `upstream`; on a conflict abort and raise Conflict."""
    # --no-update-refs: a `rebase.updateRefs` setting must never move other local branches.
    command = (["rebase", "--no-update-refs", upstream]
               + ([] if current == branch else [branch]))
    result = run("git", *command, cwd=cwd)
    if result.returncode == 0:
        return
    conflicted = git("diff", "--name-only", "--diff-filter=U", cwd=cwd).split()
    in_progress = any(Path(cwd or ".", git("rev-parse", "--git-path", name, cwd=cwd).strip())
                      .exists() for name in ("rebase-merge", "rebase-apply"))
    if in_progress:
        git("rebase", "--abort", cwd=cwd)
    if conflicted:
        raise Conflict(conflicted)
    raise RebaseError(f"`git {' '.join(command)}` failed: "
                      f"{(result.stderr or result.stdout).strip()}")


def restore(current, head):
    """Return the checkout to the branch it was on, or to its detached commit."""
    if current:
        if git("branch", "--show-current").strip() != current:
            git("switch", "--quiet", current)
    elif ref_sha("HEAD") != head:
        git("switch", "--quiet", "--detach", head)


def rebase_detached(old, upstream):
    """Rebase commit `old` onto `upstream` in a temporary detached worktree; return the new tip.

    For a branch that another worktree holds: that worktree and the local branch ref stay as
    they are. The temporary worktree is removed afterwards. When that removal fails (or git
    cannot run for it) while another error propagates, the removal failure is printed as a
    warning and the original error (a conflict among them) is kept.
    """
    with tempfile.TemporaryDirectory(prefix="rebase-ticket-") as parent:
        path = os.path.join(parent, "worktree")
        git("worktree", "add", "--quiet", "--detach", path, old)
        failed = True
        try:
            rebase("HEAD", upstream, "HEAD", cwd=path)
            new = git("rev-parse", "HEAD", cwd=path).strip()
            failed = False
        finally:
            # A git that cannot run at all (RebaseError from run) counts as a failed removal.
            try:
                removal = run("git", "worktree", "remove", "--force", path)
                problem = removal.stderr.strip() if removal.returncode != 0 else None
            except RebaseError as error:
                problem = str(error)
            if problem is not None:
                message = (f"the temporary worktree {path} could not be removed: "
                           f"{problem}; run `git worktree prune` to drop it")
                if not failed:
                    raise RebaseError(message)
                print(f"Warning: {message}", file=sys.stderr)
        return new


def patch_line(upstream, before, new, label):
    """The `Patch:` line: does the rebased `new` carry the change of `before` (#963)?

    Compared with `scripts/lib/patch_identity.py`, the merge helper's identical-patch rule
    (template ADR 0014): each head's diff against its merge base with `upstream`, through
    `git patch-id --verbatim`. A git error is reported as not checked, never as identical.
    """
    try:
        earlier, current = patch_id(upstream, before), patch_id(upstream, new)
    except GitError as error:
        return (f"Patch: not checked against {label} at {before[:12]} ({error}); the dry run "
                "of the new head decides whether it needs a review.")
    if earlier is None and current is None:
        # No diff on either side: nothing to compare, so never identical (fail closed).
        base = upstream.removeprefix("refs/remotes/")
        return (f"Patch: empty against {base}, as {label} at {before[:12]} was: there is no "
                "change to compare, so no approval carries over (template ADR 0014).")
    if same_patch(earlier, current):
        return (f"Patch: identical to {label} at {before[:12]} (git patch-id --verbatim, "
                "scripts/lib/patch_identity.py): an approval of it carries over once CI passes "
                "on the new head (template ADR 0014).")
    return (f"Patch: changed from {label} at {before[:12]} (git patch-id --verbatim): the new "
            "head needs a review of its delta.")


def commit_patch(sha):
    """The patch id of commit `sha`'s own change (against its first parent), or None."""
    return patch_id(f"{sha}^", sha)


def red_commit_lines(branch, upstream, new):
    """After a rebase to `new`, the lines about the open PR's evidence rows (#1848, #1661).

    One line per tested row whose red commit (`scripts/pr_checks.py` reads the block) is no
    longer a commit of `upstream..new`, naming the new commit that carries the same patch
    (`scripts/lib/patch_identity.py`) or `no match`; one line when no row is stale. No open
    PR, a `gh` that cannot run or fails, a body that is no text, or a git error gives one line
    saying the body was not checked; nothing raises, as the rebase is already pushed.
    """
    def not_checked(reason):
        return [f"Red commits: the PR body was not checked: {reason}."]

    try:
        # A gh that cannot run raises RebaseError here, after the push: caught below.
        listed = run("gh", "pr", "list", "--head", branch, "--state", "open", "--json",
                     "number,body")
        if listed.returncode != 0:
            return not_checked(f"`gh pr list` failed: {listed.stderr.strip()}")
        try:
            prs = json.loads(listed.stdout)
        except json.JSONDecodeError as error:
            return not_checked(f"`gh pr list` printed malformed JSON: {error}")
        if not isinstance(prs, list) or not all(
                isinstance(pr, dict) and isinstance(pr.get("body") or "", str) for pr in prs):
            return not_checked("`gh pr list` printed no list of PRs")
        if not prs:
            return not_checked(f"no open PR has the head {branch}")
        commits = git("rev-list", f"{upstream}..{new}").split()
        lines, patches = [], None
        for pr in prs:
            number, stale = pr.get("number"), []
            for _, cells in pr_checks.evidence_rows(pr.get("body") or "") or ():
                if len(cells) != len(pr_checks.EVIDENCE_HEADER):
                    continue
                name, test, red = (pr_checks.bare(cell) for cell in cells[:3])
                if (test.casefold() == pr_checks.DOC_CELL
                        or not pr_checks.RED_COMMIT.fullmatch(red)
                        or any(sha.startswith(red.casefold()) for sha in commits)):
                    continue
                stale.append((name, red))
            if not stale:
                lines.append(f"Red commits: PR #{number} names no red commit that left "
                             f"{branch}.")
                continue
            if patches is None:
                patches = {sha: commit_patch(sha) for sha in commits}
            for name, red in stale:
                try:
                    earlier = commit_patch(red)
                except GitError as error:
                    found = f"no match ({error})"
                else:
                    match = next((sha for sha, current in patches.items()
                                  if same_patch(earlier, current)), None)
                    found = (f"now {match[:12]} (the same patch, git patch-id)" if match
                             else "no match")
                lines.append(f"Red commit: PR #{number} {name} names {red}, no longer on "
                             f"{branch}: {found}")
        return lines
    except (RebaseError, GitError) as error:
        return not_checked(str(error))


def require_ticket(branch):
    """The kind of ticket branch `branch` is by its name, "sprint" or "patch" (`ticket_kind`).

    Refuses any other branch, naming both accepted shapes; a hotfix lane branch is named as one.
    """
    if HOTFIX_BRANCH.match(branch) or BACK_MERGE_BRANCH.match(branch):
        kind = "hotfix branch" if HOTFIX_BRANCH.match(branch) else "hotfix back-merge branch"
        raise RebaseError(f"{branch} is a {kind}: it is cut from a release tag or main and "
                          "merged by the maintainer, never rebased onto a sprint branch "
                          f"(template ADR 0043). It takes only {TICKET_SHAPES}")
    kind = ticket_kind(branch)
    if kind is None:
        raise RebaseError(f"{branch} is not a ticket branch: it takes only {TICKET_SHAPES}")
    return kind


def base_branch(branch, onto):
    """The branch on `origin` to rebase `branch` onto: its sprint branch, or dev for a patch
    sprint ticket; `require_ticket` has accepted its name."""
    if ticket_kind(branch) == "patch":
        return patch_base(branch, onto)
    return sprint_branch(branch, onto)


def rebase_ticket(branch, onto, config=DEFAULT_CONFIG):
    require_ticket(branch)
    rules_decide, config_requires = signing_policy(config)
    git("fetch", "--quiet", "--prune", REMOTE)
    sprint = base_branch(branch, onto)
    upstream = f"refs/remotes/{REMOTE}/{sprint}"

    old = ref_sha(f"refs/heads/{branch}")
    expected = ref_sha(f"refs/remotes/{REMOTE}/{branch}")
    if old is None and expected is None:
        raise RebaseError(f"there is no local branch {branch} and no {REMOTE}/{branch}")
    # Without a local branch (every Implementer round works detached, template ADR 0067), the
    # remote tip is used, as for a stale one.
    missing = old is None
    # A local branch that is a strict ancestor of the remote one is stale (a later round pushed
    # from a detached checkout): it holds nothing the remote lacks, so the remote tip is used.
    stale = missing or (expected is not None and expected != old and is_ancestor(old, expected))
    if expected is not None and not stale and not is_ancestor(expected, old):
        raise RebaseError(f"{REMOTE}/{branch} has commits that {branch} lacks, and {branch} has "
                          f"commits that {REMOTE}/{branch} lacks; bring them together in the "
                          "local branch first")
    top = os.path.realpath(git("rev-parse", "--show-toplevel").strip())
    current = git("branch", "--show-current").strip()
    elsewhere = checkouts().get(branch)
    held = bool(elsewhere and elsewhere != top)
    # A held or stale branch is rebased in a temporary worktree: this checkout is not touched.
    detached = held or stale
    # A current local branch this checkout is not on is rebased in a temporary worktree too,
    # and its ref is moved there: the checkout never switches branches (#963).
    aside = not detached and current != branch
    if not detached and not aside and git("status", "--porcelain",
                                          "--untracked-files=no").strip():
        raise RebaseError("the checkout has uncommitted changes; commit or set them aside")
    # A plan without rulesets has no rules to read: the config says whether to sign.
    signed = signatures_required(branch) if rules_decide else config_requires

    if missing:
        print(f"Using {REMOTE}/{branch} at {expected[:12]}: there is no local {branch} (as "
              "after rounds on a detached checkout), and none is created.")
    elif stale:
        print(f"Using {REMOTE}/{branch} at {expected[:12]}: the local {branch} at {old[:12]} is "
              "stale (a strict ancestor of it, as after a push from a detached checkout), "
              "holds nothing the remote lacks, and stays as it is.")
    else:
        print(f"Using the local {branch} at {old[:12]}.")
    if detached:
        new = rebase_detached(expected if stale else old, upstream)
    elif aside:
        new = rebase_detached(old, upstream)
        if new != old:
            # No worktree holds the branch, so only its ref moves, and only from `old`.
            git("update-ref", "-m", "rebase_ticket", f"refs/heads/{branch}", new, old)
    else:
        head = ref_sha("HEAD")
        failed = True
        try:
            rebase(branch, upstream, current)
            failed = False
        finally:
            # While another error propagates, a failed restore is a warning, not a new error.
            try:
                restore(current, head)
            except RebaseError as error:
                if not failed:
                    raise
                print(f"Warning: the checkout could not be returned to {current or head}: "
                      f"{error}", file=sys.stderr)
        new = ref_sha(f"refs/heads/{branch}")
    if new == expected:
        print(f"{branch} is already on top of {REMOTE}/{sprint}: nothing to push.")
        return 0

    problems = signature_problems(upstream, new) if signed else []
    if problems:
        if detached:
            where = f"{branch} and its worktree {elsewhere} are" if held else f"{branch} is"
            if missing:
                where, old = f"{REMOTE}/{branch} is", expected
            kept = (f"{where} unchanged at {old}; the rebased commits were made in a temporary "
                    f"worktree and are not kept (their tip was {new})")
        else:
            kept = f"The rebased branch is local only; its old tip was {old}"
        raise RebaseError(f"{branch} requires signed commits, and only a good signature "
                          f"counts ({'; '.join(problems)}); not pushed. {kept}")

    lease = f"--force-with-lease={branch}:{expected or ''}"
    source = new if detached else f"refs/heads/{branch}"
    push = ["push", "--quiet", lease, REMOTE, f"{source}:refs/heads/{branch}"]
    if held:
        print(f"{branch} is checked out in {elsewhere}: rebased in a temporary worktree; "
              "that worktree and the local branch are unchanged.")
    elif missing:
        print(f"Rebased {REMOTE}/{branch} in a temporary worktree; no local branch was "
              "created.")
    elif stale:
        print(f"Rebased {REMOTE}/{branch} in a temporary worktree; the local branch is "
              "unchanged.")
    elif aside:
        print(f"Rebased {branch} in a temporary worktree and moved the local branch to it; "
              f"this checkout stayed on {current or 'its detached HEAD'}.")
    print(f"Rebased {branch} onto {REMOTE}/{sprint}: {(expected if stale else old)[:12]} -> "
          f"{new[:12]}")
    if expected is not None:
        print(patch_line(upstream, expected, new, f"{REMOTE}/{branch}"))
    else:
        print(patch_line(upstream, old, new, f"the local {branch}"))
    print(f"Pushing: git {' '.join(push)}")
    git(*push)
    print(f"Pushed {branch}.")
    # The rebase gave every commit a new SHA: the PR body's red commits are read here (#1848).
    for line in red_commit_lines(branch, upstream, new):
        print(line)
    return 0


def subjects(revisions):
    """The subjects of the commits in `revisions`, oldest first."""
    return git("log", "--reverse", "--format=%s", revisions).splitlines()


def checkout_label(branch, mode, what):
    """How to name the checkout `mode` pushes from: `branch`, or the detached HEAD.

    Refuses a checkout on another branch, with uncommitted changes to tracked files, or with a
    rebase, merge, or cherry-pick in progress.
    """
    current = git("branch", "--show-current").strip()
    if current and current != branch:
        raise RebaseError(f"the checkout is on {current}: run {mode} on {branch}, or on a "
                          f"detached checkout of the {what} commits")
    if git("status", "--porcelain", "--untracked-files=no").strip():
        raise RebaseError("the checkout has uncommitted changes; commit or set them aside")
    for name in ("rebase-merge", "rebase-apply", "MERGE_HEAD", "CHERRY_PICK_HEAD"):
        if Path(git("rev-parse", "--git-path", name).strip()).exists():
            raise RebaseError(f"the checkout has an operation in progress ({name}); finish or "
                              "abort it first")
    return branch if current else "the detached HEAD"


def remote_at(branch, expected_sha):
    """The tip of `origin/<branch>` after the fetch; refused unless it is `expected_sha`."""
    expected = ref_sha(expected_sha)
    remote = ref_sha(f"refs/remotes/{REMOTE}/{branch}")
    if remote is None:
        raise RebaseError(f"{REMOTE}/{branch} does not exist")
    if remote != expected:
        raise RebaseError(f"{REMOTE}/{branch} is at {remote[:12]}, not {expected_sha}: it "
                          "moved since that tip; review the new tip and name it")
    return remote


def push_resolved(branch, onto, expected_sha, config=DEFAULT_CONFIG):
    """Push a rebase resolved by hand, with a lease on the remote tip the caller names."""
    require_ticket(branch)
    if not re.fullmatch(r"[0-9a-f]{7,64}", expected_sha):
        raise RebaseError(f"--resolved {expected_sha} is not a commit sha")
    rules_decide, config_requires = signing_policy(config)
    git("fetch", "--quiet", "--prune", REMOTE)
    sprint = base_branch(branch, onto)
    upstream = f"refs/remotes/{REMOTE}/{sprint}"

    label = checkout_label(branch, "--resolved", "resolved")
    remote = remote_at(branch, expected_sha)
    new = ref_sha("HEAD")
    sprint_tip = ref_sha(upstream)
    if not is_ancestor(sprint_tip, new):
        raise RebaseError(f"{label} at {new[:12]} does not contain the current {REMOTE}/{sprint} "
                          f"tip {sprint_tip[:12]}; rebase it onto {REMOTE}/{sprint} first")
    if new == remote:
        print(f"{REMOTE}/{branch} is already at {new[:12]}: nothing to push.")
        return 0
    base = git("merge-base", remote, upstream).strip()
    theirs, ours = subjects(f"{base}..{remote}"), subjects(f"{upstream}..{new}")
    if len(ours) != len(theirs):
        raise RebaseError(f"{label} has {len(ours)} commit(s) after {REMOTE}/{sprint}, and "
                          f"{REMOTE}/{branch} has {len(theirs)} commit(s) since its merge base "
                          "with it; the resolved rebase must replay the same commits")
    for index, (mine, reviewed) in enumerate(zip(ours, theirs), start=1):
        if mine != reviewed:
            raise RebaseError(f"the subject of commit {index} after {REMOTE}/{sprint} is "
                              f"{mine!r}, and on {REMOTE}/{branch} it is {reviewed!r}; the "
                              "resolved rebase must replay the same commits in order")
    # A plan without rulesets has no rules to read: the config says whether to sign.
    signed = signatures_required(branch) if rules_decide else config_requires
    problems = signature_problems(upstream, new) if signed else []
    if problems:
        raise RebaseError(f"{branch} requires signed commits, and only a good signature counts "
                          f"({'; '.join(problems)}); not pushed. {label} is unchanged at "
                          f"{new}")

    push = ["push", "--quiet", f"--force-with-lease={branch}:{remote}", REMOTE,
            f"{new}:refs/heads/{branch}"]
    print(f"Using {label} at {new[:12]}: {len(ours)} commit(s) on {REMOTE}/{sprint}, the same "
          f"subjects as {REMOTE}/{branch} at {remote[:12]}.")
    print(f"Pushing: git {' '.join(push)}")
    git(*push)
    print(f"Pushed {branch}.")
    return 0

def commit_problems(base, new, config):
    """Why the commits of `base..new` fail the subject and attribution checks of a PR.

    The checks are those of `scripts/pr_checks.py --local`, read from the same config: subject
    length (`commit_subject_max`), a scope that repeats its type or is not in `git_scopes`, an
    AI co-author trailer or "Generated with" line, and an AI author or committer identity.
    """
    try:
        _, limit = pr_checks.subject_limits(Path(config))
        scopes = pr_checks.allowed_scopes(Path(config))
    except (OSError, ValueError) as error:
        raise RebaseError(f"the config {config} could not be read: {error}")
    problems = []
    for line in git("log", "--no-merges", "--format=%H%x09%s", f"{base}..{new}").splitlines():
        sha, _, subject = line.partition("\t")
        if len(subject) > limit:
            problems.append(f"{sha[:12]}: the subject is {len(subject)} characters, more than "
                            f"commit_subject_max ({limit})")
        if pr_checks.repeats_type(subject):
            problems.append(f"{sha[:12]}: the subject repeats its type as the scope")
        if pr_checks.scope_problems([subject], scopes):
            problems.append(f"{sha[:12]}: the subject's scope is not in git_scopes")
    for line in pr_checks.attribution_lines(git("log", "--format=%B", f"{base}..{new}")):
        problems.append(f"AI attribution: {line.strip()}")
    identities = git("log", "--format=%H%x09%an%x09%ae%x09%cn%x09%ce", f"{base}..{new}")
    problems += [f"AI identity: {found}" for found in pr_checks.ai_identities(identities)]
    return problems


def differing_paths(old, new):
    """The paths whose content or mode differs between the trees of `old` and `new`."""
    output = git("-c", "core.quotePath=false", "diff", "--no-ext-diff", "--no-textconv",
                 "--no-renames", "--ignore-submodules=none", "--name-only", "-z", old, new,
                 "--")
    return sorted(path for path in output.split("\0") if path)


def same_tree(old, new):
    """Whether commits `old` and `new` have the same tree id (#496): no diff setting applies."""
    return git("rev-parse", f"{old}^{{tree}}") == git("rev-parse", f"{new}^{{tree}}")


def push_rewrite(branch, onto, reviewed_sha, config=DEFAULT_CONFIG):
    """Push a rewrite of the reviewed history whose tree and base are the reviewed head's.

    The approval of the reviewed head carries over through the identical-patch rule of
    `scripts/agent_merge.py` (template ADRs 0014 and 0047): an identical tree on an unchanged
    merge base is an identical patch.
    """
    require_ticket(branch)
    if not re.fullmatch(r"[0-9a-f]{7,64}", reviewed_sha):
        raise RebaseError(f"--reviewed {reviewed_sha} is not a commit sha")
    rules_decide, config_requires = signing_policy(config)
    git("fetch", "--quiet", "--prune", REMOTE)
    sprint = base_branch(branch, onto)
    upstream = f"refs/remotes/{REMOTE}/{sprint}"

    label = checkout_label(branch, "--rewrite", "rewritten")
    remote = remote_at(branch, reviewed_sha)
    new = ref_sha("HEAD")
    if new == remote:
        print(f"{REMOTE}/{branch} is already at {new[:12]}: nothing to push.")
        return 0
    # The base first: a rebase changes the tree too, and the base is the cause to name.
    base = git("merge-base", remote, upstream).strip()
    new_base = run("git", "merge-base", new, upstream).stdout.strip()
    if new_base != base:
        raise RebaseError(f"the merge base of {label} with {REMOTE}/{sprint} is "
                          f"{new_base[:12] or 'none'}, not the reviewed head's {base[:12]}; a "
                          "rewrite keeps the base: rewrite on the reviewed base, then rebase "
                          "without --rewrite")
    if not same_tree(remote, new):
        where = ", ".join(differing_paths(remote, new)) or "paths git diff does not list"
        raise RebaseError(f"the tree of {label} at {new[:12]} differs from the reviewed head "
                          f"{remote[:12]} in {where}; a rewrite keeps the "
                          "reviewed tree byte for byte: push the change for review instead")
    problems = commit_problems(base, new, config)
    if problems:
        raise RebaseError(f"the rewritten commits fail the PR checks ({'; '.join(problems)}); "
                          f"not pushed. {label} is unchanged at {new}")
    # A plan without rulesets has no rules to read: the config says whether to sign.
    signed = signatures_required(branch) if rules_decide else config_requires
    problems = signature_problems(base, new) if signed else []
    if problems:
        raise RebaseError(f"{branch} requires signed commits, and only a good signature counts "
                          f"({'; '.join(problems)}); not pushed. {label} is unchanged at "
                          f"{new}")

    push = ["push", "--quiet", f"--force-with-lease={branch}:{remote}", REMOTE,
            f"{new}:refs/heads/{branch}"]
    count = len(subjects(f"{base}..{new}"))
    print(f"Using {label} at {new[:12]}: {count} commit(s) on the reviewed base {base[:12]}, "
          f"the same tree as the reviewed head {remote[:12]}.")
    print(f"Pushing: git {' '.join(push)}")
    git(*push)
    print(f"Pushed {branch}. An approval of {remote} carries over to {new}: an identical "
          "patch against the base (scripts/agent_merge.py, template ADRs 0014 and 0047).")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("branch", help="the ticket branch, <type>/ticket-<N>.<M>-<slug>, or "
                                       "<type>/<slug> of a patch sprint ticket")
    parser.add_argument("--onto", metavar="SPRINT_BRANCH",
                        help="the sprint branch to rebase onto (default: from the ticket id; "
                             "dev for a patch sprint ticket, which also takes --onto dev)")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--resolved", metavar="EXPECTED_REMOTE_SHA",
                       help="push a rebase resolved by hand, with a lease on this remote tip")
    modes.add_argument("--rewrite", action="store_true",
                       help="push a rewrite of the reviewed history with the same tree id and "
                            "base, with a lease on --reviewed; merge commits' subjects are "
                            "not checked, their messages, identities and signatures are")
    parser.add_argument("--reviewed", metavar="REVIEWED_SHA",
                        help="with --rewrite: the reviewed remote head (7 to 64 hex digits; "
                             "the lease uses the full sha it names)")
    args = parser.parse_args(argv)
    if args.rewrite != (args.reviewed is not None):
        parser.error("--rewrite and --reviewed <sha> go together")
    try:
        if args.rewrite:
            return push_rewrite(args.branch, args.onto, args.reviewed, args.config)
        if args.resolved is not None:
            return push_resolved(args.branch, args.onto, args.resolved, args.config)
        return rebase_ticket(args.branch, args.onto, args.config)
    except Conflict as conflict:
        files = ", ".join(conflict.args[0])
        print(f"Error: rebasing {args.branch} stopped on a conflict in {files}; the rebase was "
              f"aborted, {args.branch} is unchanged, and nothing was pushed. Rebase it by hand "
              "(the Lead hands it to an Implementer), then push with --resolved "
              "<reviewed remote sha>.", file=sys.stderr)
        return 3
    except RebaseError as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
