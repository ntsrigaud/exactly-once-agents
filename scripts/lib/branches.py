"""Branch names of the hierarchical sprint model (`git-orchestration` Section 4).

One definition for every script that reads a branch name: `scripts/agent_merge.py` routes a
merge by them, `scripts/agents_clean.py` finds the base of finished work by them, and
`scripts/rebase_ticket.py` finds the sprint branch of a ticket by them. A copy that drifts lets
one script accept a branch that another refuses.

A sprint inserted between two others takes a letter: sprint 2b, tickets 2b.1, 2b.2, ...

- `main`, `dev`: the long-lived branches.
- `feat/sprint-<N>-<slug>`: a sprint branch, where `<N>` is a number with an optional letter.
- `<type>/ticket-<N>.<M>-<slug>`: a ticket of sprint `<N>`, `<type>` its Conventional type.
- `<type>/<slug>`: a ticket of a patch sprint, a sprint issue without a `**Sprint branch**:`
  line, whose ticket PRs go into `dev` (`agile-workflow` Section 3, Patch sprints). Its name alone
  does not make it one: the `**Ticket branch**:` line of an open ticket under a patch sprint
  must name it, which a script that reads issues checks (`scripts/rebase_ticket.py`).
- `proto/<name>`: a prototype integration branch (`prototype` delivery mode).
- `docs/sprint-<N>-changelog`: the Integrator's changelog branch of sprint `<N>`.
- `hotfix/X.Y.Z-<slug>`: a hotfix of the released version, cut from its tag, whose PR goes into
  `main`; `X.Y.Z` is the next patch of the latest release (template ADR 0043), or, in a
  calendar-versioned project, `X.Y.Z.N` the next micro segment of it (`0.26.45.1` after
  `v0.26.45`, #613).
- `chore/hotfix-X.Y.Z-into-dev`: the back-merge branch of hotfix `X.Y.Z`, cut from `main` when
  the back-merge PR from `main` into `dev` conflicts.

The hotfix PR, the back-merge PR and the `dev` -> sprint catch-up PR are maintainer-merged in
every delivery mode: `hotfix_lane` names them for the merge helper's refusal, and
`hotfix_route_problem` checks the base and version of a hotfix lane branch for
`scripts/pr_checks.py`. No ruleset covers a hotfix branch, so `branch_kind` returns None for it.

`ticket_kind` is the one definition of a ticket branch of a sprint or of a patch sprint (#617):
`scripts/rebase_ticket.py`, `scripts/sprint_issues.py`, `scripts/agent_merge.py` and
`scripts/agents_clean.py` read it, and `TICKET_SHAPES` names both shapes in their messages.

The Project Sync component (`components/project-sync/project_sync.py`) carries the same
`SPRINT_BRANCH`, `TICKET_BRANCH`, `HOTFIX_BRANCH` and `BACK_MERGE_BRANCH` patterns; a test
compares their text, not the `re.ASCII` flag these carry (#1504).

It also holds the rules each kind of branch carries in each delivery mode (template ADR 0008),
the rulesets in `.agents/rulesets/` that set them, and the check against the rules GitHub
reports. `scripts/governance_check.py` checks every kind with it, and `scripts/agent_merge.py`
checks the base of the PR it merges: one implementation, so the drift check and the merge gate
never disagree. `rulesets_available` is the one reader of the `rulesets` setting, which tells
both scripts whether the plan has rulesets at all.
"""
import re

LONG_LIVED = ("main", "dev")
# Every pattern with `\d` takes re.ASCII: Python's `\d` matches any Unicode decimal digit, so a
# look-alike `docs/sprint-<Arabic-Indic 3>-changelog` read as a changelog branch (#1504). No
# pattern with `\d` uses `\w`, `\s`, `\b` or IGNORECASE, the other things the flag changes.
SPRINT_BRANCH = re.compile(r"^feat/sprint-\d+[a-z]?-", re.ASCII)
# A ticket split by the size cap continues its number: ticket 36.1, then 36.1b (#487).
TICKET_BRANCH = re.compile(r"^[a-z]+/ticket-\d+[a-z]?\.\d+[a-z]?-", re.ASCII)
PROTOTYPE_BRANCH = re.compile(r"^proto/[a-z0-9][a-z0-9._-]*$")
# The Integrator's changelog PR into its own sprint branch (template ADR 0011).
CHANGELOG_BRANCH = re.compile(r"^docs/sprint-(\d+[a-z]?)-changelog$", re.ASCII)
SPRINT_ID = re.compile(r"^feat/sprint-(\d+[a-z]?)-", re.ASCII)
TICKET_SPRINT_ID = re.compile(r"^[a-z]+/ticket-(\d+[a-z]?)\.\d+[a-z]?-", re.ASCII)
# The ticket number `<N>.<M>` of a ticket branch, and its split letter (#487).
TICKET_ID = re.compile(r"^[a-z]+/ticket-(\d+[a-z]?\.\d+)([a-z]?)-", re.ASCII)
# The whole name of a sprint ticket branch: TICKET_BRANCH, then a slug.
_SPRINT_TICKET_NAME = re.compile(r"[a-z]+/ticket-\d+[a-z]?\.\d+[a-z]?-[A-Za-z0-9._-]+",
                                 re.ASCII)
# A patch sprint's ticket branch (Sprint 12, #233): a Conventional type and a lower-case slug.
# A slug that starts like a ticket, sprint, or release branch (`ticket-9`, `sprint-9`,
# `release-3`) must take that branch's own form.
_PATCH_TICKET_NAME = re.compile(r"(?:feat|fix|docs|style|refactor|perf|test|build|ci|chore|"
                                r"revert)/(?!(?:ticket|sprint|release)-v?\d)"
                                r"[a-z0-9]+(?:-[a-z0-9]+)*", re.ASCII)
TICKET_SHAPES = ("`<type>/ticket-<N>.<M>-<slug>` (a ticket of a sprint), or `<type>/<slug>` "
                 "when the **Ticket branch**: line of an open ticket under a patch sprint (a "
                 "sprint issue without a **Sprint branch**: line) names it")
# The hotfix lane (template ADR 0043): a version of three or four parts without leading zeros
# (`0.22.1`, or `0.26.45.1` in a calendar-versioned project, #613), then a slug.
_VERSION = r"(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(?:\.(0|[1-9]\d*))?"
HOTFIX_BRANCH = re.compile(rf"^hotfix/{_VERSION}-[a-z0-9]+(?:-[a-z0-9]+)*$", re.ASCII)
BACK_MERGE_BRANCH = re.compile(rf"^chore/hotfix-{_VERSION}-into-dev$", re.ASCII)
RELEASE_TAG = re.compile(rf"^v{_VERSION}$", re.ASCII)


TICKET_LINE = re.compile(r"^\*\*Ticket branch\*\*: `([^`\s]+)`\s*$")


def ticket_line_branch(body):
    """The branch the first line of a ticket issue body names, or None.

    The board sync, `sprint_issues.py`, and `rebase_ticket.py` all read only the first line
    (`agile-workflow` Section 3): a `**Ticket branch**:` line further down does not name it.
    """
    first = (body if isinstance(body, str) else "").split("\n", 1)[0]
    found = TICKET_LINE.match(first)
    return found.group(1) if found else None


def ticket_kind(name):
    """"sprint" for a `<type>/ticket-<N>.<M>-<slug>` branch, "patch" for a `<type>/<slug>` name a
    patch sprint ticket may take, or None for any other name: `main`, `dev`, sprint, prototype,
    changelog, release, hotfix, back-merge and agent worktree branches among them (#617).

    "patch" says only that the name has the shape: the branch is a patch sprint ticket once the
    `**Ticket branch**:` line of an open ticket under a patch sprint names it.
    """
    if TICKET_BRANCH.match(name or "") and _SPRINT_TICKET_NAME.fullmatch(name):
        return "sprint"
    if _PATCH_TICKET_NAME.fullmatch(name or ""):
        return "patch"
    return None


def sprint_prefix(ticket_branch):
    """`feat/sprint-<N>-` for a ticket branch of sprint `<N>`, or None for any other name."""
    match = TICKET_SPRINT_ID.match(ticket_branch or "")
    return f"feat/sprint-{match.group(1)}-" if match else None


def _version(pattern, name):
    match = pattern.match(name or "")
    return tuple(int(part) for part in match.groups() if part is not None) if match else None


def hotfix_version(branch):
    """(X, Y, Z), or (X, Y, Z, N), of a `hotfix/<version>-<slug>` branch, or None for any other
    name."""
    return _version(HOTFIX_BRANCH, branch)


def latest_release(tags):
    """The highest version among release tags `vX.Y.Z` and `vX.Y.Z.N`, as a tuple of its parts
    (`v0.26.45.1` is above `v0.26.45` and below `v0.26.46`); None when there is none."""
    versions = [version for version in (_version(RELEASE_TAG, tag) for tag in tags) if version]
    return max(versions, default=None)


def next_patch(version):
    """The patch version after (X, Y, Z): (X, Y, Z+1)."""
    major, minor, patch = version
    return major, minor, patch + 1


def next_hotfix_versions(version):
    """The two versions a hotfix of the release `version` may take, one per scheme (#613): the
    next patch (X, Y, Z+1), and the next micro segment, (X, Y, Z, 1) after (X, Y, Z) or
    (X, Y, Z, N+1) after (X, Y, Z, N). The project's scheme picks one; the branch names it."""
    major, minor, patch = version[:3]
    micro = version[3] if len(version) > 3 else 0
    return (major, minor, patch + 1), (major, minor, patch, micro + 1)


def hotfix_lane(head, base):
    """"hotfix", "back-merge" or "catch-up" for a PR of the hotfix lane; otherwise None.

    hotfix       a `hotfix/X.Y.Z-<slug>` head, into any base (it belongs in `main`)
    back-merge   `main`, or a `chore/hotfix-X.Y.Z-into-dev` head, into `dev`
    catch-up     `dev` into a sprint branch, which takes the fix after the back-merge
    The maintainer merges each of them in every delivery mode (template ADR 0043).
    """
    if HOTFIX_BRANCH.match(head or ""):
        return "hotfix"
    if base == "dev" and (head == "main" or BACK_MERGE_BRANCH.match(head or "")):
        return "back-merge"
    if head == "dev" and SPRINT_BRANCH.match(base or ""):
        return "catch-up"
    return None


def hotfix_route_problem(head, base, tags):
    """Why a hotfix lane branch's PR is wrong, or None (always None for other branches).

    A hotfix PR goes into `main`, and its version is the next hotfix version of the latest release
    tag among `tags`: the next patch for a three-part version, the next micro segment for a
    four-part one (#613); a back-merge branch's PR goes into `dev` (template ADR 0043).
    """
    version = hotfix_version(head)
    if version is not None:
        if base != "main":
            return (f"a hotfix PR goes into main, not {base} (template ADR 0043); "
                    f"retarget {head} to main")
        released = latest_release(tags)
        if released is None:
            return (f"no release tag vX.Y.Z found to cut {head} from (template ADR 0043); "
                    "fetch the tags, or fix the defect through dev")
        patch, micro = next_hotfix_versions(released)
        if version not in (patch, micro):
            tag, patch, micro = (".".join(map(str, v)) for v in (released, patch, micro))
            return (f"{head} is not the next hotfix version of the latest release v{tag} "
                    f"(template ADR 0043); name it hotfix/{patch}-<slug>, or "
                    f"hotfix/{micro}-<slug> in a four-part version scheme")
        return None
    if BACK_MERGE_BRANCH.match(head or "") and base != "dev":
        return (f"a hotfix back-merge PR goes into dev, not {base} (template ADR 0043); "
                f"retarget {head} to dev")
    return None


# Rule types of GitHub rulesets, as REST `rules/branches/<branch>` reports them.
BASE_RULES = frozenset({"pull_request", "required_status_checks", "non_fast_forward"})
RESTRICTED_UPDATES = "update"
RULESETS = ".agents/rulesets"
# Where the mode-switch checklist applies the rulesets.
SETUP_STEP = "setup skill, Step 5c"
UPDATES_BLOCK_MERGES = "restricted updates here blocks agent merges this mode delegates"


def branch_kind(branch):
    """"long-lived", "sprint", or "prototype" for a branch the rulesets cover; otherwise None."""
    if branch in LONG_LIVED:
        return "long-lived"
    if SPRINT_BRANCH.match(branch or ""):
        return "sprint"
    if PROTOTYPE_BRANCH.match(branch or ""):
        return "prototype"
    return None


def expected_rules(mode, signed, branch):
    """(required, forbidden) rule types on `branch` in delivery `mode`; None: nothing expected.

    main, dev        pull request, required checks, no deletion or force push, and restricted
                     updates, so only a bypass actor (the maintainer) merges
    feat/sprint-*    pull request, required checks, no force push; restricted updates in
                     supervised mode only (otherwise agents could not merge tickets)
    proto/*          prototype mode only: pull request, required checks, no force push, and no
                     restricted updates (agents merge sprints into it)
    signatures       required on all of them when `signed` is true
    """
    kind, extra = branch_kind(branch), {"required_signatures"} if signed else set()
    if kind == "long-lived":
        return BASE_RULES | extra | {"deletion", RESTRICTED_UPDATES}, set()
    if kind == "sprint" and mode == "supervised":
        return BASE_RULES | extra | {RESTRICTED_UPDATES}, set()
    if kind == "sprint" or (kind == "prototype" and mode == "prototype"):
        return BASE_RULES | extra, {RESTRICTED_UPDATES}
    return None


def ruleset_file(mode, branch):
    """The file in `.agents/rulesets/` that sets the rules `mode` expects on `branch`, or None."""
    kind = branch_kind(branch)
    if kind == "long-lived":
        return f"{RULESETS}/protected-branches.json"
    if kind == "sprint":
        suffix = ".supervised" if mode == "supervised" else ""
        return f"{RULESETS}/sprint-branches{suffix}.json"
    if kind == "prototype":
        return f"{RULESETS}/prototype-branches.json"
    return None


def restricting_rulesets(rules, forbidden):
    """The ids of the rulesets that set a `forbidden` rule type among `rules`, sorted."""
    return sorted({rule.get("ruleset_id") for rule in rules if rule["type"] in forbidden},
                  key=str)


def rule_problems(mode, branch, rules, required, forbidden):
    """How `rules` (GitHub's entries for `branch`) differ from what `mode` expects there."""
    problems = []
    missing = sorted(required - {rule["type"] for rule in rules})
    if missing:
        problems.append(f"missing rules: {', '.join(missing)}")
    if restricting_rulesets(rules, forbidden):
        problems.append(f"{UPDATES_BLOCK_MERGES}; apply {ruleset_file(mode, branch)}")
    return problems


# `.agents/config.json → "rulesets"` (#226): an absent key means "available".
RULESETS_SETTING = ("available", "unavailable")


def rulesets_available(config):
    """Whether the repository's plan has branch rulesets that `rules/branches` reports.

    "unavailable" is the maintainer's acknowledgement that the plan (a private repository on
    GitHub Free) has no rulesets, so there is no server-side boundary to check. Raises
    ValueError for any value other than "available" or "unavailable".
    """
    value = config.get("rulesets", "available")
    if not isinstance(value, str) or value not in RULESETS_SETTING:
        raise ValueError(f"unknown rulesets value {value!r} in .agents/config.json; "
                         f"use one of {', '.join(RULESETS_SETTING)}")
    return value == "available"
