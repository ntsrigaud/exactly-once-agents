#!/usr/bin/env python3
"""Link a sprint's ticket issues under its sprint issue and check them before dispatch.

The Lead runs it at sprint start (`agile-workflow` Section 3), once the sprint issue and the
ticket issues exist. For each ticket issue it:
- links the ticket as a sub-issue of the sprint issue, unless it is already linked. GitHub allows
  one parent per issue: a ticket under another issue (a parked ticket revived in a later
  sprint, #461) is reported and left alone, unless --move is given; with --move it is moved
  (the link sends `replace_parent=true`) and the old and new parent are printed;
- checks that the first line of the ticket's body is
  "**Ticket branch**: `<type>/ticket-<N>.<M>-<slug>`" (the board sync and the merge helper find
  the ticket by that line). Two other issue kinds name their own branch there: the sprint
  changelog `docs/sprint-<N>-changelog` and the release `chore/release-<semver>` (a `v` before
  the version is accepted). A patch sprint, whose sprint issue has no `**Sprint branch**:` line,
  also accepts `<type>/<slug>` (its ticket PRs go into `dev`, `agile-workflow` "Patch sprints").
  Both ticket shapes are `ticket_kind` of `scripts/lib/branches.py`, the one definition the
  rebase, merge and clean helpers also read (#617).
  A missing or malformed line is reported, never written: the branch name is the author's
  decision;
- checks a well-formed `**Owns**:` line in `## Plan note` on every sprint or patch ticket
  (template ADR 0064), read with `scripts/lib/owns.py`; the changelog and release issues need
  no such line;
- checks a `**Resolves**:` line, which a ticket planned from a reported issue carries right
  after its branch line: each such line must read "**Resolves**: #<n>" or "#<n>, #<m>" (the
  board sync reads it to integrate a reported issue split across several tickets, #754). A
  ticket without the line passes; a malformed one is reported, never written. A line inside a
  fenced code block (a quoted template example) is not the ticket's own and is ignored (#794);
- sets the sprint issue's milestone on the ticket when the ticket has none. A ticket that has a
  milestone keeps it; when a ticket moved with --move keeps a milestone other than the sprint
  issue's, a warning names both (#512);
- sets the sprint issue's milestone on each issue a well-formed `**Resolves**:` line names when
  it has none, so the release closes it with the milestone (#935). One already in another
  milestone is never moved: a warning names the ticket, the issue and both milestones. A closed
  resolved issue, or one now in another repository (a transferred issue), is skipped with a
  note. A gh call that fails on a resolved issue is that ticket's problem;
- reads a ticket or resolved issue again right before setting its milestone, and leaves one
  that gained a milestone since the first read as it is, with the warning that names both
  milestones when it is not the sprint's (#991). A resolved issue closed or transferred to
  another repository since that read is skipped with the same note, and no milestone is
  written (#1045).

With --unlink it does the inverse for a ticket taken out of the sprint (#1336): it removes the
ticket's sub-issue link to the sprint issue and nothing else, so the ticket keeps its milestone
and its body is not checked. A ticket not under the sprint is named and left alone. --unlink
and --move exclude each other.

It is a dry run by default: it prints each action it would take and changes nothing. With
--apply it performs the writes. Running it again is safe: a linked ticket is not linked twice,
an unlinked one is not unlinked twice, and a ticket or resolved issue with a milestone is not
changed.

The repository is `github_repo` in .agents/config.json, else the one `gh repo view` names.
Sub-issues are linked through the REST API with the ticket's database `id`, not its number. A
ticket's current parent is the `parent_issue_url` field of the issue.

Exit codes: 0 every ticket is linked (or would be) and names its branch; 1 a ticket lacks the
branch line, has a malformed `**Resolves**:` line, is under another issue without --move, or a
gh call failed (each is named); 2 usage error.

Usage: scripts/sprint_issues.py [--move | --unlink] [--apply] <sprint-issue> <ticket-issue>...
"""
import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lib.branches import CHANGELOG_BRANCH, ticket_kind, ticket_line_branch  # noqa: E402
# The lines of a body outside fenced code: `scripts/sprint_preflight.py` reads its headings
# through it, and `resolves_problem` its `**Resolves**:` lines (#794). Its one home is
# `scripts/lib/fences.py` (#1505); the name stays importable from this script.
from lib.fences import unfenced_lines  # noqa: E402
# template ADR 0064: the structured ownership line in `## Plan note`. Its one reader is
# `scripts/lib/owns.py` (#964); the names stay importable from this script.
from lib.owns import (  # noqa: E402,F401
    GENERATED_MIRRORS, OWN_ITEM, OWNS_LINE, is_generated_mirror, items_overlap,
    normalize_own_path, own_items, owns_problem, parse_own_items,
)

CONFIG = Path(__file__).resolve().parents[1] / ".agents" / "config.json"
# The release issue's version-bump branch: `chore/release-3.7.0` (the form of #105, #119, #138),
# also with a `v` before the version.
RELEASE_BRANCH = re.compile(r"chore/release-v?\d+\.\d+\.\d+")
# The sprint issue's own branch line: a sprint without one is a patch sprint.
SPRINT_LINE = re.compile(r"^\*\*Sprint branch\*\*:", re.MULTILINE)
# An issue's API URL: `https://api.github.com/repos/<owner>/<repo>/issues/<number>`.
ISSUE_URL = re.compile(r"/repos/([^/]+/[^/]+)/issues/(\d+)$")
# An issue's repository: `https://api.github.com/repos/<owner>/<repo>`.
REPOSITORY_URL = re.compile(r"/repos/([^/]+/[^/]+)$")
TICKET_FORMS = ("**Ticket branch**: `<type>/ticket-<N>.<M>-<slug>`, "
                "`docs/sprint-<N>-changelog`, or `chore/release-<semver>`")
PATCH_FORMS = ("**Ticket branch**: `<type>/ticket-<N>.<M>-<slug>`, `<type>/<slug>`, "
               "`docs/sprint-<N>-changelog`, or `chore/release-<semver>`")
# A ticket planned from a reported issue names it, right after its branch line (#754). The board
# sync reads the same patterns (`components/project-sync/project_sync.py`; a test compares them).
RESOLVES_LINE = re.compile(r"^\*\*Resolves\*\*:(.*)$", re.MULTILINE)
RESOLVES_VALUE = re.compile(r"\s*#[1-9]\d*(?:\s*,\s*#[1-9]\d*)*\s*")
RESOLVES_FORM = "**Resolves**: #<n>[, #<m>]"
HEADING = re.compile(r"^ {0,3}(#{1,6})[ \t]+(.*?)[ \t#]*$")
LEADING_NUMBER = re.compile(r"^\s*(\d+)\b")
ISSUE_COLUMN = re.compile(r"#([1-9]\d*)")
CHANGELOG_PATH = "CHANGELOG.md"


class GhError(Exception):
    """A gh call failed."""


def gh(*args):
    try:
        result = subprocess.run(["gh", *args], capture_output=True, text=True, check=False)
    except OSError as error:
        raise GhError(f"`gh` could not run: {error}")
    if result.returncode != 0:
        raise GhError(f"`gh {' '.join(args)}` failed: {result.stderr.strip()}")
    return result.stdout


def gh_json(*args):
    output = gh(*args)
    try:
        return json.loads(output)
    except ValueError:
        raise GhError(f"`gh {' '.join(args)}` returned no JSON")


def repository():
    """`github_repo` from the config when it is set, else the checkout's GitHub repository."""
    try:
        configured = json.loads(CONFIG.read_text()).get("github_repo") or ""
    except (OSError, ValueError):
        configured = ""
    if configured and "{{" not in configured:
        return configured
    return gh("repo", "view", "--json", "nameWithOwner", "--jq", ".nameWithOwner").strip()


def ticket_branch(body, patch=False):
    """The branch the first line of `body` names, or None when it names no accepted branch.

    `patch` (a sprint without a sprint branch) also accepts `<type>/<slug>`.
    """
    name = ticket_line_branch(body)
    if not name:
        return None
    kind = ticket_kind(name)
    if kind == "sprint" or (patch and kind == "patch"):
        return name
    if CHANGELOG_BRANCH.match(name) or RELEASE_BRANCH.fullmatch(name):
        return name
    return None


def cells(row):
    row = row.strip()
    if row.startswith("|"):
        row = row[1:]
    if row.endswith("|"):
        row = row[:-1]
    return [cell.strip() for cell in row.split("|")]


def section(body, title):
    """The lines under the first `## <title>` heading outside code fences; None when missing."""
    lines = None
    for line in unfenced_lines(body):
        match = HEADING.match(line)
        if match and len(match.group(1)) <= 2:
            if lines is not None:
                break
            if len(match.group(1)) == 2 and match.group(2).strip() == title:
                lines = []
            continue
        if lines is not None:
            lines.append(line)
    return lines


def ticket_waves(sprint_body):
    """The wave number of each ticket issue from the sprint's `## Tickets` table."""
    lines = section(sprint_body or "", "Tickets")
    if lines is None:
        return {}
    table = [line for line in lines if line.strip().startswith("|")]
    if len(table) < 2:
        return {}
    header = cells(table[0])
    if "Issues" not in header or "Wave" not in header:
        return {}
    issue_at, wave_at = header.index("Issues"), header.index("Wave")
    waves = {}
    for row in table[2:]:
        values = cells(row)
        if issue_at >= len(values) or wave_at >= len(values):
            continue
        found = ISSUE_COLUMN.search(values[issue_at])
        wave = LEADING_NUMBER.match(values[wave_at])
        if found and wave:
            waves[int(found.group(1))] = int(wave.group(1))
    return waves


def shared_path_claims(items, shared_paths):
    """The shared paths both sides treat as owned when listed on either ticket."""
    claimed = {item["path"] for item in items}
    return [path for path in shared_paths if path in claimed]


def overlap_between(items_a, items_b, shared_paths):
    """Errors and warnings for one ticket pair (template ADR 0064)."""
    errors, warnings = [], []
    for path in shared_paths:
        if any(item["path"] == path for item in items_a) and any(
                item["path"] == path for item in items_b):
            errors.append((path, path, True))
    if CHANGELOG_PATH in {i["path"] for i in items_a} and CHANGELOG_PATH in {
            i["path"] for i in items_b}:
        errors.append((CHANGELOG_PATH, CHANGELOG_PATH, True))
    for left in items_a:
        for right in items_b:
            if not items_overlap(left, right):
                continue
            if left["scope"] and right["scope"]:
                warnings.append((left, right))
            else:
                errors.append((left, right, False))
    return errors, warnings


def wave_overlap_problems(tickets, waves, shared_paths):
    """Every same-wave ownership overlap across open tickets."""
    errors, warnings = [], []
    by_wave = {}
    for number, items in tickets.items():
        wave = waves.get(number)
        if wave is None:
            continue
        by_wave.setdefault(wave, []).append((number, items))
    for members in by_wave.values():
        for index, (n1, items1) in enumerate(members):
            for n2, items2 in members[index + 1:]:
                pair_errors, pair_warnings = overlap_between(items1, items2, shared_paths)
                for left, right, _forced in pair_errors:
                    path_a = left["path"] if isinstance(left, dict) else left
                    path_b = right["path"] if isinstance(right, dict) else right
                    errors.append(
                        f"#{n1} and #{n2} both claim {path_a!r} in the same wave: move one "
                        f"ticket to a later wave or scope both items (`{path_a}` and `{path_b}`)")
                for left, right in pair_warnings:
                    warnings.append(
                        f"Warning: #{n1} ({left['raw']}) and #{n2} ({right['raw']}) overlap in "
                        "the same wave with scopes: confirm the scopes are disjoint")
    return errors, warnings


def dispatch_overlap_problems(number, items, others, shared_paths):
    """Overlap of one dispatch against other started tickets."""
    errors, warnings = [], []
    for other_number, other_items in others:
        pair_errors, pair_warnings = overlap_between(items, other_items, shared_paths)
        for left, right, _forced in pair_errors:
            path_a = left["path"] if isinstance(left, dict) else left
            path_b = right["path"] if isinstance(right, dict) else right
            errors.append(
                f"#{number} overlaps #{other_number} on {path_a!r} while #{other_number} is "
                f"already in flight: move one ticket to a later wave or scope both items "
                f"(`{path_a}` and `{path_b}`)")
        for left, right in pair_warnings:
            warnings.append(
                f"Warning: #{number} ({left['raw']}) and #{other_number} ({right['raw']}) "
                f"overlap while #{other_number} is in flight with scopes: confirm the scopes "
                "are disjoint")
    return errors, warnings


def load_shared_paths(config):
    from agent_merge import DEFAULT_SHARED_PATHS, path_list
    return list(path_list(config, "shared_paths", DEFAULT_SHARED_PATHS))


def resolves_problem(body):
    """The problem of the first malformed `**Resolves**:` line of `body` outside a code fence,
    or None when every such line is `**Resolves**: #<n>[, #<m>]` or there is none (#754, #794)."""
    for line in unfenced_lines(body):
        found = RESOLVES_LINE.match(line)
        if found and not RESOLVES_VALUE.fullmatch(found.group(1)):
            return (f"its line {found.group(0).strip()!r} is not {RESOLVES_FORM}, the reported "
                    "issues it resolves in this repository")
    return None


def resolved_numbers(body):
    """The issue numbers the well-formed `**Resolves**:` lines of `body` name, outside a code
    fence, in order and once each (#935)."""
    numbers = []
    for line in unfenced_lines(body):
        found = RESOLVES_LINE.match(line)
        if found and RESOLVES_VALUE.fullmatch(found.group(1)):
            for text in ISSUE_COLUMN.findall(found.group(1)):
                if int(text) not in numbers:
                    numbers.append(int(text))
    return numbers


def milestone_name(milestone):
    """`<number> (<title>)` for a milestone object, or `<number>` when it has no title."""
    title = milestone.get("title")
    return f"{milestone.get('number')} ({title})" if title else str(milestone.get("number"))


def read_resolved(base, repo, number):
    """Resolved issue `number` and why it is skipped, or None when it is open in `repo`.

    A transferred issue answers from its new repository (`repository_url`), which this sprint's
    milestone does not reach; a closed issue no longer waits for the release. Raises GhError.
    """
    resolved = gh_json("api", f"{base}/{number}")
    found = REPOSITORY_URL.search(resolved.get("repository_url") or "")
    if found and found.group(1).lower() != repo.lower():
        return resolved, f"it is in {found.group(1)}, not {repo}"
    if (resolved.get("state") or "open").lower() != "open":
        return resolved, "it is closed"
    return resolved, None


def milestone_resolved(base, repo, number, body, milestone, apply):
    """Give each issue the ticket resolves the sprint's `milestone` when it has none (#935).

    One already in another milestone is left as it is and warned about: the maintainer decides
    whether it moves. Right before a write, the issue is read again: one closed or transferred
    since the first read is skipped with the same note (#1045), and one that gained a milestone
    is left as it is (#991). Raises GhError naming the resolved issue when a gh call fails.
    """
    for resolved_number in resolved_numbers(body):
        try:
            resolved, skipped = read_resolved(base, repo, resolved_number)
            if not skipped and not resolved.get("milestone") and apply:
                # Read it again right before the write (#991): the REST API has no
                # conditional update, so this narrows the window in which a milestone set
                # since the first read would be overwritten. A close or a transfer in that
                # window is the same skip as the first read, not a new milestone decision
                # (#1045).
                resolved, skipped = read_resolved(base, repo, resolved_number)
            if skipped:
                print(f"#{resolved_number} (resolved by #{number}) is skipped: {skipped}")
                continue
            kept = resolved.get("milestone")
            if not kept and apply:
                gh("api", "-X", "PATCH", f"{base}/{resolved_number}",
                   "-F", f"milestone={milestone['number']}")
                print(f"set milestone {milestone['number']} on #{resolved_number} "
                      f"(resolved by #{number})")
                continue
            if kept and kept.get("number") != milestone["number"]:
                print(f"Warning: #{number} resolves #{resolved_number}, which is in milestone "
                      f"{milestone_name(kept)}, not the sprint's milestone "
                      f"{milestone_name(milestone)}: left unchanged, so it closes with its own "
                      "release; the maintainer moves it by hand if it should close with this one",
                      file=sys.stderr)
            elif not kept:
                print(f"would set milestone {milestone['number']} on #{resolved_number} "
                      f"(resolved by #{number})")
        except GhError as error:
            raise GhError(f"its resolved issue #{resolved_number}: {error}")


def parent_of(ticket, repo):
    """The ticket's parent as `#<n>` (this repository) or `<owner>/<repo>#<n>`; None if none."""
    url = ticket.get("parent_issue_url")
    if not url:
        return None
    found = ISSUE_URL.search(url)
    if not found:
        return url
    owner_repo, number = found.groups()
    if owner_repo.lower() == repo.lower():
        return f"#{number}"
    return f"{owner_repo}#{number}"


def positive(text):
    try:
        number = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not an issue number: {text}")
    if number < 1:
        raise argparse.ArgumentTypeError(f"not an issue number: {text}")
    return number


def parse_args(argv):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--apply", action="store_true",
                        help="perform the writes (default: a dry run that changes nothing)")
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--move", action="store_true",
                        help="move a ticket that is under another issue (replace_parent=true)")
    action.add_argument("--unlink", action="store_true",
                        help="remove each ticket's sub-issue link to the sprint; its milestone "
                             "stays")
    parser.add_argument("sprint", type=positive, help="the sprint issue number")
    parser.add_argument("tickets", type=positive, nargs="+", help="the ticket issue numbers")
    args = parser.parse_args(argv)
    if args.sprint in args.tickets:
        parser.error(f"#{args.sprint} is the sprint issue, not a ticket")
    if len(set(args.tickets)) != len(args.tickets):
        parser.error("a ticket is named twice")
    return args


def warn_kept_milestone(number, sprint, kept, milestone):
    """Warn that ticket `number` keeps milestone `kept` when it is not the sprint's."""
    if kept is not None and milestone is not None and kept != milestone:
        print(f"Warning: #{number} keeps its milestone {kept}, not the sprint #{sprint}'s "
              f"milestone {milestone}: change it by hand if the ticket moves milestone",
              file=sys.stderr)


def check_ticket(base, sprint, number, linked, milestone, apply, patch=False, move=False,
                 repo="", milestone_title=None):
    """Link, check, and milestone one ticket and the issues it resolves. Returns its problem,
    or None."""
    ticket = gh_json("api", f"{base}/{number}")
    parent = parent_of(ticket, repo)
    if number in linked or parent == f"#{sprint}":
        print(f"#{number} already linked under #{sprint}")
    elif parent is not None and not move:
        return (f"it is a sub-issue of {parent}, not of the sprint #{sprint}: GitHub allows one "
                f"parent, so pass --move to move it under #{sprint}")
    elif parent is not None:
        if apply:
            gh("api", "-X", "POST", f"{base}/{sprint}/sub_issues",
               "-F", f"sub_issue_id={ticket['id']}", "-F", "replace_parent=true")
            print(f"moved #{number} from {parent} to #{sprint}")
        else:
            print(f"would move #{number} from {parent} to #{sprint}")
        warn_kept_milestone(number, sprint, (ticket.get("milestone") or {}).get("number"),
                            milestone)
    elif apply:
        gh("api", "-X", "POST", f"{base}/{sprint}/sub_issues",
           "-F", f"sub_issue_id={ticket['id']}")
        print(f"linked #{number} under #{sprint}")
    else:
        print(f"would link #{number} under #{sprint}")

    if milestone is not None and not ticket.get("milestone"):
        if apply:
            # Read it again right before the write (#991), as for a resolved issue.
            kept = (gh_json("api", f"{base}/{number}").get("milestone") or {}).get("number")
            if kept is None:
                gh("api", "-X", "PATCH", f"{base}/{number}", "-F", f"milestone={milestone}")
                print(f"set milestone {milestone} on #{number}")
            else:
                warn_kept_milestone(number, sprint, kept, milestone)
        else:
            print(f"would set milestone {milestone} on #{number}")

    body = ticket.get("body") or ""
    if ticket_branch(body, patch) is None:
        return "the first line of its body is not " + (PATCH_FORMS if patch else TICKET_FORMS)
    problem = resolves_problem(body)
    if problem:
        return problem
    if milestone is not None:
        milestone_resolved(base, repo, number, body,
                           {"number": milestone, "title": milestone_title}, apply)
    name = ticket_line_branch(body)
    if ticket_kind(name) is None:
        return None
    return owns_problem(body)


def unlink_ticket(base, sprint, number, linked, apply, repo=""):
    """Remove ticket `number`'s sub-issue link to `sprint`, the inverse of the link (#1336).

    Its milestone and body are left as they are. A ticket not under the sprint is named and left
    alone, so a second run writes nothing. Raises GhError when a gh call fails.
    """
    ticket = gh_json("api", f"{base}/{number}")
    parent = parent_of(ticket, repo)
    if number not in linked and parent != f"#{sprint}":
        where = f"it is a sub-issue of {parent}" if parent else "it has no parent"
        print(f"#{number} is not linked under #{sprint} ({where}): left as it is")
    elif apply:
        gh("api", "-X", "DELETE", f"{base}/{sprint}/sub_issue",
           "-F", f"sub_issue_id={ticket['id']}")
        print(f"unlinked #{number} from #{sprint}; its milestone stays")
    else:
        print(f"would unlink #{number} from #{sprint}; its milestone stays")


def unlink_issues(args, base, repo, linked):
    """Unlink each ticket of `args` from the sprint; return the exit status."""
    problems = []
    for number in args.tickets:
        try:
            unlink_ticket(base, args.sprint, number, linked, args.apply, repo)
        except GhError as error:
            problems.append((number, str(error)))
    for number, problem in problems:
        print(f"Error: #{number}: {problem}", file=sys.stderr)
    return 1 if problems else 0


def sprint_issues(args):
    repo = repository()
    base = f"repos/{repo}/issues"
    try:
        sprint = gh_json("api", f"{base}/{args.sprint}")
        pages = gh_json("api", "--paginate", "--slurp", f"{base}/{args.sprint}/sub_issues")
    except GhError as error:
        print(f"Error: sprint #{args.sprint}: {error}", file=sys.stderr)
        return 1
    linked = {item["number"] for page in pages for item in page}
    milestone = (sprint.get("milestone") or {}).get("number")
    milestone_title = (sprint.get("milestone") or {}).get("title")
    patch = not SPRINT_LINE.search(sprint.get("body") or "")
    if not args.apply:
        print("dry run: nothing is changed; pass --apply to make these changes")
    if args.unlink:
        return unlink_issues(args, base, repo, linked)
    if milestone is None:
        print(f"sprint #{args.sprint} has no milestone: none is set on its tickets")
    if patch:
        print(f"sprint #{args.sprint} has no **Sprint branch**: line: a patch sprint, whose "
              "tickets may also use `<type>/<slug>` branches")

    problems = []
    for number in args.tickets:
        try:
            problem = check_ticket(base, args.sprint, number, linked, milestone, args.apply,
                                   patch, args.move, repo, milestone_title)
        except GhError as error:
            problem = str(error)
        if problem:
            problems.append((number, problem))
    for number, problem in problems:
        print(f"Error: #{number}: {problem}", file=sys.stderr)
    return 1 if problems else 0


def main(argv=None):
    args = parse_args(argv)
    try:
        return sprint_issues(args)
    except GhError as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
