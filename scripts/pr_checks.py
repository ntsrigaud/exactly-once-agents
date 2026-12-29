#!/usr/bin/env python3
"""Pull request hygiene checks (template ADR 0009).

Run by the `PR Hygiene` workflow on every PR event, including title and body edits, and by the
Universal Quality Gate on PRs. It checks:

  title        Conventional Commits format: <type>(<scope>): <summary>, and the same length
               range as commit subjects; an author in `issue_reference_exempt_authors` skips
               the length only (#1137)
  scopes       neither the title nor any non-merge commit subject repeats its type as the scope
               (`docs(docs)`); a scope names the area changed. When `git_scopes` in
               .agents/config.json lists scopes, the title's and each non-merge commit
               subject's scope must be one of them (a subject without a scope passes); a
               missing or empty list skips that rule
  subjects     no non-merge commit subject is longer than `commit_subject_max` in
               .agents/config.json (default 75); one longer than `commit_subject_target`
               (default 70) passes with a warning that names the commit. A commit whose
               author email is the GitHub noreply address of a login in
               `issue_reference_exempt_authors` (`<id>+<login>@users.noreply.github.com`)
               skips the length, and the log names it (#1278); the author name alone
               exempts nothing
  bodies       no non-merge commit body line is longer than `commit_body_max` (default 72):
               one that is warns, naming the commit and the line, and fails only when
               `commit_body_enforce` is `true` (default `false`, #884). A line that cannot
               wrap is exempt: one token with no space (a bare URL, a long path), an
               indented code line (four spaces or a tab), and a line inside a ``` fence.
               The subject line is not a body line
  attribution  no AI co-author trailer or "Generated with" line in the commits or the body
  identities   no commit authored or committed by an AI identity (AGENTS.md §8)
  issue        the body names the PR's issue: `Closes #N` (or Fixes, Resolves) for the PR that
               completes it, `Refs #N` for an earlier one, so the board tracks the work under
               its sprint (`agile-workflow`). The references are read with
               `closing.referenced` of `scripts/lib/closing.py`, the closed-ticket reader's
               parser (#1503): `#N`, `GH-N`, `owner/repo#N` and the issue URL of this
               repository, outside code fences; one to another repository names no issue,
               and the failure names it. A PR whose author (PR_AUTHOR) is listed in
               `issue_reference_exempt_authors` skips this row, the body row, and the title
               length only (its commits skip the subject length by their author email, the
               subjects row above): an exact login, matched ignoring case, with no globbing
               (template ADR 0031). A value that is not a list of non-empty strings fails the
               check and exempts no one
  body         the body follows the git-orchestration Section 5 structure (#701): on the lines
               GitHub surely shows outside code (`fences.strict_lines` of
               `scripts/lib/fences.py`, as for the evidence block, the `## Outside Owns`
               entries and a hotfix's reproduction section below, #1503), its first heading is `## <first entry>` of `pr_body_sections` in
               .agents/config.json, each later entry is a `##` heading after the one before
               it (a prefix match on whole words: `## Verification & Empirical Evidence`
               passes for `Verification`), and a listed `Context & Motivation` section holds a
               `- **Goal / Problem**:` bullet. An empty or missing list turns the row off; an
               author in `issue_reference_exempt_authors` skips it, and a local run, which has
               no body, too; a value that is not a list of heading texts fails
  acceptance   the body's evidence block, the `| Criterion | Test | Red commit | Command |`
               table under `## Verification` whose format git-orchestration Section 5 states,
               answers each criterion id (`scripts/lib/acceptance.py`) of the ticket the body
               closes, and names no id the ticket lacks (#1164). The closed tickets and the
               exemption are read with `scripts/lib/closing.py`, the merge helper's reader too
               (#1337): `Closes #N`, `Closes owner/repo#N` and the issue URL of this repository
               (GITHUB_REPOSITORY in CI, the `origin` remote in a local run), outside code
               fences (an inline code span is read); a closing reference to another
               repository fails the row, naming it. A sprint PR (`feat/sprint-*` into `dev`
               or `proto/*`), a changelog PR (`docs/sprint-<N>-changelog` into
               `feat/sprint-<N>-*`), a release PR into `main`, a `Refs`-only body, and a
               ticket without ids pass with a note; an exempt author and a local run without
               --body-file skip it. The ticket is read
               from the API in CI (as the title is, below) and with `gh issue view` in a local
               run; a closed ticket that cannot be read fails the row, naming it, and without
               a token (CI) or gh (local) no row is shown
  ownership    a warning, never a failure (#964): a ticket PR changes a path outside the
               `**Owns**:` line of the ticket its body closes (template ADR 0064), read with
               `scripts/lib/owns.py`, the reader of the sprint scripts. The changed paths are
               `git diff --name-only --no-renames` from the merge base, so a rename counts as
               both its paths; a path is owned by its file, a directory with a trailing `/`,
               a glob, or a scoped entry, generated mirrors (`.claude/skills/`,
               `.grok/agents/`) are left out, and test files are not exempt. The warning
               names each path and the ticket. A path the body lists with a reason in a
               `## Outside Owns` section, outside code fences, draws none: one list item per
               path, `- `<path>`: <reason>`, the path a file, a directory with a trailing `/`
               or a glob; an item without a reason still warns. Several closed tickets own
               what any of them lists. The row is skipped with a notice for a sprint,
               changelog or release PR (as the acceptance row tells them), a body without
               `Closes #N`, and tickets of which none has a readable line; its notice names
               a closing reference to another repository; an exempt author
               and a local run without --body-file skip it. It reads the ticket as the
               acceptance row does, once for both, and without a token (CI) or gh (local) no
               row is shown
  changelog  a sprint changelog PR (head branch `docs/sprint-<N>-changelog`, the
               CHANGELOG_BRANCH pattern of scripts/lib/branches.py) adds or removes no line
               of CHANGELOG.md outside its `## [Unreleased]` section, compared with the merge
               base, and keeps the `## ` headings (only a first `## [Unreleased]` may be
               added, above the releases); the message names the first such line and its
               section (#460). The row
               runs only for that branch: the one backfill PR template ADR 0039 allows to add
               `### Highlights` to released sections is a ticket branch, so it is not checked
  highlights   a PR that changes CHANGELOG.md (compared with the merge base) and whose
               `## [Unreleased]` section has a `### Highlights` line passes the check of
               `python3 scripts/release_notes.py <version> --ref HEAD --unreleased`, run by
               import on the head's file: the block is the section's first `###` heading, not
               empty, and within the `release_notes_max_*` limits of .agents/config.json; it
               fails with the script's reason (template ADR 0039, #1463). The version names
               only the notes' links, so the row needs none. A section without the line passes,
               the state between releases; a PR that leaves CHANGELOG.md alone shows no row
  hotfix      a PR from a hotfix lane branch (template ADR 0043; HOTFIX_BRANCH and
               BACK_MERGE_BRANCH of scripts/lib/branches.py): a `hotfix/X.Y.Z-<slug>` PR goes
               into `main`, and X.Y.Z is the next patch of the highest `vX.Y.Z` or `vX.Y.Z.N`
               tag (`git tag --list v*`), or X.Y.Z.N its next micro segment in a four-part
               version scheme (#613); a `chore/hotfix-X.Y.Z-into-dev` PR goes into `dev`. The
               row runs only for those branches; a back-merge from `main` and a catch-up from
               `dev` have no rule here
  reproduction a `hotfix/X.Y.Z-<slug>` PR's body has a `## Reproduces on vX.Y.(Z-1)` section
               (`vX.Y.Z` for `hotfix/X.Y.Z.1-<slug>`, `vX.Y.Z.(N-1)` for a later micro
               segment N; the latest release tag when the hotfix follows it, as `v0.26.45.1`
               for `hotfix/0.26.46-<slug>`, #629), naming the release the hotfix patches,
               that holds the command and
               its failing output on that tag in fenced blocks (at least two lines inside closed
               fences);
               the row cannot run the command, the Reviewer runs it on a checkout of the tag
               (#612). A local run has no body, so it skips the row
  release base a PR into `main` from any head but a hotfix branch (a full HOTFIX_BRANCH match;
               a malformed `hotfix/` head is checked too) fails
               while `main` holds a non-merge commit its head lacks (`git log --no-merges
               <head>..<base>`): a released hotfix that was not brought back into `dev`, which
               the release PR would conflict with or drop. The message lists the commits and
               names the back-merge (template ADR 0043 decision 5, #612). A release PR's own
               merge commit stays on `main` only, so merge commits are not counted
  pipeline     a warning, never a failure (#620): a `hotfix/X.Y.Z-<slug>` PR into `main` is
               published by the release pipeline of its base, the tag it was cut from, not by
               `dev`'s (template ADR 0043). The row compares the configured pipeline paths
               (`release_pipeline_paths` in .agents/config.json, default
               DEFAULT_PIPELINE_PATHS: the Release workflow, the project's release hook, and the
               release scripts) between the base and `dev` (`origin/dev`, else a local `dev`), and
               when they differ names each file and lists `git log <base>..dev -- <paths>`: port
               what the hotfix needs into the hotfix PR, or say in its body why not. With no `dev`
               ref the row is skipped; a value that is not a list of non-empty strings, or an
               entry that is absolute or has a `..` segment, fails, as does a git error
  head case    the PR's head branch (GITHUB_HEAD_REF) does not differ only in case from a name
               the push filter of ci.yml covers: `main`, `dev`, `feat/sprint-*` (template ADR
               0055). `Dev`, `MAIN`, and `Feat/Sprint-1-x` fail: GitHub compares strings ignoring
               case, so the gate's `pull_request` run is skipped, and no push run is known to
               cover such a head. Every other name passes. The row does not tell forks apart: a
               fork's head named so fails too, though its gate runs. A local run on a detached
               HEAD has no branch name, so it skips the row
  adr links    every `**Amended by**:` link and `**Status**: Superseded by` link that the PR
               adds to an ADR (a numbered `NNNN-*.md` file in `.agents/decisions/` or
               `docs/adr/`), compared with the merge base, names an ADR whose `**Status**` at
               the head starts with `Accepted`: the line is added in the PR that accepts the
               new ADR (`adr-management`). The message names the file, the line, and the
               linked ADR's status; a link already at the base is not checked again
  dup. head    a warning, never a failure (#616): another open PR comes from this PR's head
               branch (the PR's `head.label`, so a fork's branch of the same name is another
               head), a duplicate record of one piece of work. It reads the API as the title
               and body do (below); without it, and in a local run, it prints no row. A
               long-lived head (`dev`, `main`, `integration_branch`, `proto/<name>`) is not
               checked: a release PR and a catch-up PR come from `dev` by design.
               Whether the issue the body names shares its `**Ticket branch**:` line with
               another open issue is not checked here: the workflows' token has no `issues`
               permission. The board sync's `Duplicates` section reports it

A range that contains a merge commit, in a PR whose base is `dev` or `main` (a sprint PR, a release
PR; GITHUB_BASE_REF), skips the per-commit subject length, body width, and identity rules with a
notice and a summary row, and checks against `git_scopes` only the title and the commits on its
first-parent line (`git log --first-parent --no-merges`), the ones made on the PR's own branch: a
commit reached only through a merge's second parent was checked on its own ticket PR. A PR into
any other base (a sprint branch, `proto/*`) keeps every rule, merge commits or not. Its title,
scopes, trailers, and body are always checked.

Inputs come from the environment: PR_TITLE, PR_BODY, PR_AUTHOR (the event payload's
`pull_request.user.login`, the only source of the author, printed so the log shows it), BASE_SHA,
HEAD_SHA, GITHUB_BASE_REF, GITHUB_HEAD_REF (the PR's branch, which Actions sets on
`pull_request` events), and the checkout's .agents/config.json (read from the working
directory, if present). Both workflows run on `pull_request` and check out its merge ref, so
that config is the one the PR head carries, not one an older ref controls (a test in
test_pr_checks.py keeps them so). Results are printed, added to $GITHUB_STEP_SUMMARY when it is
set, and any failure exits 1.

When PR_NUMBER, GITHUB_TOKEN, and GITHUB_REPOSITORY are all set, the title and body are read from
the PR as it is now (GET /repos/{repo}/pulls/{number}, under GITHUB_API_URL), so a rerun after an
edit sees the edited text, not the event payload's (#301). The token is sent only when it is safe
in a header (printable ASCII, no space, CR, or LF: a header check, not a token format, #385), only
to an https GITHUB_API_URL with a host and no user information, and a redirect is refused rather
than followed with it. An invalid PR_NUMBER, GITHUB_REPOSITORY, or token, an unsafe URL, any API
error, or an unexpected response prints a warning and falls back to PR_TITLE and PR_BODY. The text stays data: it is never passed to a shell.

Before a push (#302), `python3 scripts/pr_checks.py --local <base>` runs the checks that need no
PR on the commits of the current branch since `git merge-base <base> HEAD`: commit scopes,
subject length, body width, AI attribution in the commits, commit identities, and the changelog
sections when the current branch is a changelog branch, the Release Highlights block when the
commits change CHANGELOG.md, on any branch or a detached HEAD, the hotfix route when it is a hotfix lane
branch, the release base when <base> names `main` (compared with that ref), the pipeline
parity of a hotfix branch when <base> names `main`, the case of the
current branch's name, and the ADR links. It needs no token and no environment;
`--title "<title>"` also checks a planned PR title, and `--body-file <path>` with `--local`
also runs the Issue Reference, PR Body Sections, Acceptance Evidence, and Ticket Ownership
rows on that draft (the last two read the ticket with gh; Ticket Ownership judges the
committed changes since the merge base). PR_AUTHOR is not read. The head is the checked-out
branch, none on a detached HEAD; `--head <branch>` names it instead, so the rows judged by head
and base (a sprint PR's exemption, the changelog sections, the head case) see the PR's head:
`scripts/sprint_integrate.py --preflight` passes the sprint branch (#1337).
"""
import argparse
import difflib
import http.client
import json
import os
import posixpath
import re
import shutil
import subprocess
import sys
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lib import acceptance, closing, fences, owns  # noqa: E402
from lib.branches import (  # noqa: E402
    BACK_MERGE_BRANCH, CHANGELOG_BRANCH, HOTFIX_BRANCH, LONG_LIVED, hotfix_route_problem,
    hotfix_version, latest_release, next_hotfix_versions)

TYPES = ("feat", "fix", "docs", "style", "refactor", "perf", "test", "build", "ci", "chore",
         "revert")
TITLE = re.compile(r"^(" + "|".join(TYPES) + r")(\([a-zA-Z0-9_./-]+\))?: .+$")
SCOPE = re.compile(r"^[a-z]+\(([^)]*)\)!?:")
SCOPE_HINT = ("First reuse the listed scope that covers the area (listed: {allowed}); check how "
              "earlier commits to the same files were scoped with `git log --format=%s -- <file>`. "
              "Only when none covers the area, omit the scope or stop and report the missing "
              "scope with its reason; never pick a listed scope with another meaning to pass the check")
REPEATED_SCOPE = re.compile(r"^(" + "|".join(f"{t}\\({t}" for t in TYPES) + r")\):")
# Shared with scripts/agent_merge.py (a test keeps them identical).
AI_ATTRIBUTION = re.compile(
    r"^co-authored-by:.*(claude|anthropic|openai|chatgpt|gpt-[0-9]|copilot|gemini|codex|cursor|devin|aider)|generated (with|by) \[?(claude|chatgpt|copilot|gemini|codex|cursor|aider)",
    re.IGNORECASE | re.MULTILINE)
# A commit author or committer name or email that is an AI tool's own identity (#99): the
# vendor and tool names above as a whole login or name (`claude[bot]`, `copilot-swe-agent[bot]`,
# `Claude Code`), or its `<id>+<login>@users.noreply.github.com` email. A human whose name only
# contains such a word (`Claudette`, `Claude Dupont`) passes. Shared with scripts/agent_merge.py
# (a test keeps them identical).
AI_IDENTITY = re.compile(
    r"^(?:(?:\d+\+)?(?:github |[a-z0-9_-]*[-_])?(?:claude|anthropic|openai|chatgpt|gpt-[0-9]|copilot|gemini|codex|cursor|devin|aider)(?:[-_][a-z0-9_-]*)?(?: code| agent)?(?:\[bot\])?(?:@users\.noreply\.github\.com)?|noreply@(?:anthropic|openai)\.com|claude (?:opus|sonnet|haiku|code)(?: [a-z0-9.-]+)*|anthropic claude|openai codex|devin ai|gemini code assist|google-labs-jules(?:\[bot\])?|[^<>@]+ \(aider\))$",
    re.IGNORECASE)
DEFAULT_SUBJECT_TARGET = 70
DEFAULT_BODY_MAX = 72
# Bases whose PRs aggregate merged ticket PRs (a sprint PR into dev, a release PR into main).
AGGREGATE_BASES = ("dev", "main")
# With LONG_LIVED, what the push filter of ci.yml covers (a test compares them).
PUSH_COVERED_PREFIX = "feat/sprint-"
DEFAULT_SUBJECT_MAX = 75
CONFIG = Path(".agents") / "config.json"
# GITHUB_REPOSITORY as Actions sets it: owner/name, nothing that changes the API path. Use it
# with fullmatch: `$` alone would accept a trailing newline.
REPOSITORY = re.compile(r"(?!\.+/)[A-Za-z0-9_.-]+/(?!\.+\Z)[A-Za-z0-9_.-]+")
# What may go in the Authorization header: printable ASCII with no space, CR, LF, or other
# control character. It guards the header, not a token format: the Actions `github.token` is not
# limited to `[A-Za-z0-9_]` (#385, which restored this rule after #336 narrowed it). Use it with
# fullmatch: `$` alone would accept a trailing newline.
TOKEN = re.compile(r"[\x21-\x7e]+")
CHANGELOG_FILE = "CHANGELOG.md"
UNRELEASED = "## [Unreleased]"
UNRELEASED_LABEL = "Unreleased"
# The release summary's heading, as scripts/release_notes.py reads it (template ADR 0039).
HIGHLIGHTS_HEADING = "### Highlights"
NOTES_COMMAND = "python3 scripts/release_notes.py <version> --ref HEAD --unreleased"
# The ADR directories the template knows: its own decisions and a project's (`adr-management`).
ADR_DIRECTORIES = (".agents/decisions", "docs/adr")
ADR_FILE = re.compile(r"[0-9]{4}-[^/]*\.md")
ADR_STATUS = re.compile(r"^\*\*Status\*\*:\s*(.*?)\s*$")
# The lines that link an earlier ADR to the later one that amends or supersedes it.
ADR_BACK_LINK = re.compile(r"^(?:\*\*Amended by\*\*:|\*\*Status\*\*:\s*Superseded by\b)")
URL_SCHEME = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")
MARKDOWN_LINK = re.compile(r"\[[^\]]*\]\(([^)\s#]+)(?:#[^)]*)?\)")
PR_NUMBER = re.compile(r"[0-9]+")  # ASCII digits only; str.isdigit() accepts other scripts.
# A hotfix PR's evidence that the defect is in the release it patches (template ADR 0043, #612).
REPRODUCES_HEADING = re.compile(r"^##\s+Reproduces on\s+(\S+)\s*$")
HEADING = re.compile(r"^#{1,2}\s")
# The binary digits of a line's index, as the spaces and tabs `_kept` appends to the line.
LINE_TAG = str.maketrans("01", " \t")
LINE_UNTAG = str.maketrans(" \t", "01")
# The kinds of `fenced_lines` GitHub may show outside code: a heading on one ends a section.
SHOWN = ("text", "hidden")
# A PR body's structure (git-orchestration Section 5, #701): an ATX heading of any level, its
# level and text, and the goal bullet the `## Context & Motivation` section opens with.
BODY_HEADING = re.compile(r"^ {0,3}(#{1,6})(?:[ \t]+(.*?))?(?:[ \t]+#+)?[ \t]*$")
GOAL_SECTION = "Context & Motivation"
GOAL_BULLET = re.compile(r"^\s*[-*+]\s+\*\*Goal / Problem\*\*")
# The one way into `main` besides the release PR: a hotfix branch (template ADR 0043).
RELEASE_BASE = "main"
SHOWN_COMMITS = 5
# The release pipeline a hotfix merge into `main` runs as its base holds it (#620): the Release
# workflow, the project's release hook, and the scripts the workflow calls. A project with its own
# pipeline lists its files in `release_pipeline_paths`, which replaces this default.
DEFAULT_PIPELINE_PATHS = (".github/workflows/release.yml", ".github/actions/project-release/",
                          "scripts/release_publish.py", "scripts/release_notes.py",
                          "scripts/release_tag.py")
# The `dev` refs the parity row compares with: the remote's first, as a CI checkout has it.
DEV_REFS = ("origin/dev", "dev")
API_TIMEOUT = 10
# The acceptance evidence block (git-orchestration Section 5, #1164): a table under the body's
# `## Verification` heading with one row per criterion id of the ticket the PR closes, read
# with `scripts/lib/closing.py`, the merge helper's reader too (#1337).
EVIDENCE_SECTION = "Verification"
EVIDENCE_HEADER = ("Criterion", "Test", "Red commit", "Command")
EVIDENCE_HINT = ("answer each criterion id of the ticket with a row of the evidence block, the "
                 "`| Criterion | Test | Red commit | Command |` table under `## Verification` "
                 "(git-orchestration Section 5, Acceptance evidence)")
DOC_CELL = "doc"
CRITERION_CELL = re.compile(r"AC[1-9][0-9]*")
RED_COMMIT = re.compile(r"[0-9a-fA-F]{7,40}")
EMPTY_CELLS = ("", "-", "—", "n/a")
TABLE_CELL_SEPARATOR = re.compile(r"(?<!\\)\|")
# The PR body section that lists the changed paths outside the ticket's `**Owns**:` line, each
# with its reason (#964): a list item that starts with the path in backticks.
OUTSIDE_OWNS_SECTION = "Outside Owns"
OUTSIDE_OWNS_FORM = "- `<path>`: <reason>"
OUTSIDE_OWNS_ENTRY = re.compile(r"^ {0,3}[-*+][ \t]+`([^`]+)`(.*)$")
OUTSIDE_OWNS_BARE = f" (listed under `## {OUTSIDE_OWNS_SECTION}` without a reason)"
GH_TIMEOUT = 30


class RefuseRedirects(urllib.request.HTTPRedirectHandler):
    """Treat a 3xx as an error: urllib would resend the Authorization header to its target."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, f"redirect refused ({msg})", headers, fp)


def token_url(api):
    """True when the token may be sent to `api`: https, a host, and no user information."""
    try:
        parts = urllib.parse.urlsplit(api)
        return (parts.scheme == "https" and bool(parts.hostname) and "@" not in parts.netloc)
    except ValueError:
        return False


def title_problems(title):
    if not TITLE.match(title or ""):
        return [f"PR title '{title}' does not follow Conventional Commits: <type>(<scope>): <summary>"]
    if repeats_type(title):
        return [f"PR title '{title}' repeats its type as the scope; name the area changed, or omit the scope"]
    return []


def repeats_type(subject):
    return bool(REPEATED_SCOPE.match(subject))


def allowed_scopes(path=CONFIG):
    """`git_scopes` from the config at `path`: a list of scopes, or None when it is absent.

    A value that is not a list of non-empty strings raises ValueError.
    """
    config = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    scopes = config.get("git_scopes")
    if scopes is None:
        return None
    if type(scopes) is not list or not all(type(s) is str and s for s in scopes):
        raise ValueError(f"git_scopes in {path} must be a list of scope names, not {scopes!r}")
    return scopes


def configured_integration_branch(path=CONFIG):
    """`integration_branch` from the config at `path` when it is a non-empty string, else None
    (the board sync reports a malformed value; template ADR 0010)."""
    config = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    value = config.get("integration_branch") if isinstance(config, dict) else None
    return value if isinstance(value, str) and value else None


def pipeline_paths(path=CONFIG):
    """`release_pipeline_paths` from the config at `path`; DEFAULT_PIPELINE_PATHS when it is
    absent or null. A value that is not a list of non-empty strings raises ValueError (#620),
    as does an entry that leaves the repository: an absolute path or one with a `..` segment."""
    config = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    paths = config.get("release_pipeline_paths") if isinstance(config, dict) else None
    if paths is None:
        return list(DEFAULT_PIPELINE_PATHS)
    if type(paths) is not list or not paths or not all(type(p) is str and p for p in paths):
        raise ValueError(f"release_pipeline_paths in {path} must be a list of paths, not "
                         f"{paths!r}")
    outside = [p for p in paths if posixpath.isabs(p) or ".." in p.split("/")]
    if outside:
        raise ValueError(f"release_pipeline_paths in {path} must list paths inside the "
                         f"repository, relative and without `..`, not {outside!r}")
    return paths


def exempt_authors(path=CONFIG):
    """`issue_reference_exempt_authors` from the config at `path`; [] when it is absent.

    A value that is not a list of non-empty strings raises ValueError (template ADR 0031).
    """
    config = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    authors = config.get("issue_reference_exempt_authors", [])
    if type(authors) is not list or not all(type(a) is str and a for a in authors):
        raise ValueError(f"issue_reference_exempt_authors in {path} must be a list of GitHub "
                         f"logins, not {authors!r}; no author is exempt")
    return authors


def body_sections(path=CONFIG):
    """`pr_body_sections` from the config at `path`; [] when it is absent (#701).

    Each entry is a heading's text without its `## ` marker. A value that is not a list of
    non-blank one-line strings, or an entry that starts with `#`, raises ValueError.
    """
    config = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    sections = config.get("pr_body_sections", []) if isinstance(config, dict) else []
    if type(sections) is not list or not all(
            type(s) is str and s.strip() and not s.lstrip().startswith("#")
            and "\n" not in s and "\r" not in s for s in sections):
        raise ValueError(f"pr_body_sections in {path} must be a list of heading texts without "
                         f"their `## ` marker, such as \"Verification\", not {sections!r}")
    return sections


def body_structure_problems(body, sections):
    """What the body lacks of the structure `sections` names, as a list of problems (#701).

    Only headings on "text" lines of `fenced_lines` count, so a heading inside code or HTML
    GitHub may hide is not counted; a section still ends at any heading GitHub may show (a
    "hidden" one too). The body's first heading is `## <first
    entry>`; each later entry is a `##` heading after the one before it, its text the entry or
    the entry followed by more words (`## Verification & Empirical Evidence` for
    `Verification`). When `Context & Motivation` is listed, its section holds a
    `- **Goal / Problem**:` bullet. An empty `sections` checks nothing.
    """
    if not sections:
        return []
    lines = fenced_lines(body)
    headings, ends = [], []
    for index, (line, kind) in enumerate(lines):
        match = BODY_HEADING.match(line) if kind in SHOWN else None
        if match and kind == "text":
            headings.append((index, len(match.group(1)), (match.group(2) or "").strip()))
        if match and len(match.group(1)) <= 2:
            ends.append(index)

    names = names_section
    problems = []
    if not headings:
        problems.append(f"the body has no heading: its first heading is `## {sections[0]}`")
    elif not names(sections[0], *headings[0][1:]):
        problems.append(f"the first heading is `{lines[headings[0][0]][0].strip()}`, not "
                        f"`## {sections[0]}`")
    found, after = {}, 0
    for position, entry in enumerate(sections):
        at = next((n for n, heading in enumerate(headings[after:], after)
                   if names(entry, *heading[1:])), None)
        if at is None:
            if position:
                previous = sections[position - 1]
                problems.append(f"the body has no `## {entry}` heading"
                                + (f" after `## {previous}`" if previous in found else ""))
            continue
        found[entry], after = at, at + 1
    if GOAL_SECTION in found:
        start = headings[found[GOAL_SECTION]][0]
        end = next((index for index in ends if index > start), len(lines))
        if not any(kind == "text" and GOAL_BULLET.match(line)
                   for line, kind in lines[start + 1:end]):
            problems.append(f"the `## {GOAL_SECTION}` section has no `- **Goal / Problem**:` "
                            "bullet restating the goal")
    return problems


def is_exempt(author, authors):
    """True when `author` is one of `authors`: the exact login, ignoring case."""
    return bool(author) and author.casefold() in {a.casefold() for a in authors}


# GitHub's noreply address for a login, with or without the account id: the author email of
# a commit Dependabot or Renovate makes (`49699333+dependabot[bot]@users.noreply.github.com`).
NOREPLY = re.compile(r"(?:[0-9]+\+)?([^@+\s]+)@users\.noreply\.github\.com", re.IGNORECASE)


def exempt_commit_author(email, authors):
    """The entry of `authors` whose GitHub noreply address `email` is, else None (#1278).

    A commit carries no login, so the author email names it; the author name alone never does,
    since anyone can sign as `dependabot[bot]`.
    """
    match = NOREPLY.fullmatch((email or "").strip())
    login = match.group(1).casefold() if match else None
    return next((a for a in authors if a.casefold() == login), None)


def scope_problems(subjects, scopes):
    """The subjects whose scope is not in `scopes`; none when `scopes` is None or empty."""
    if not scopes:
        return []
    found = []
    for subject in subjects:
        match = SCOPE.match(subject)
        if match and match.group(1) not in scopes:
            found.append(subject)
    return found


def attribution_lines(text):
    return [line for line in (text or "").splitlines() if AI_ATTRIBUTION.search(line)]


def is_ai_identity(identity):
    return bool(AI_IDENTITY.match((identity or "").strip()))


def ai_identities(log):
    """Lines of `%H%x09%an%x09%ae%x09%cn%x09%ce` whose author or committer is an AI identity."""
    found = []
    for line in log.splitlines():
        sha, *fields = line.split("\t")
        for role, name, email in (("author", *fields[0:2]), ("committer", *fields[2:4])):
            if is_ai_identity(name) or is_ai_identity(email):
                found.append(f"{sha[:12]}: {role} {name} <{email}>")
    return found


def subject_limits(path=CONFIG):
    """(target, max) from the config at `path`; the defaults when the file or a key is absent.

    A configured max below the default target lowers the target to it. Both must be positive
    integers and the target at most the max; otherwise ValueError.
    """
    config = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    limit = config.get("commit_subject_max", DEFAULT_SUBJECT_MAX)
    if type(limit) is not int or limit < 1:
        raise ValueError(f"commit_subject_max in {path} must be a positive integer, "
                         f"not {limit!r}")
    target = config.get("commit_subject_target", min(DEFAULT_SUBJECT_TARGET, limit))
    if type(target) is not int or target < 1:
        raise ValueError(f"commit_subject_target in {path} must be a positive integer, "
                         f"not {target!r}")
    if target > limit:
        raise ValueError(f"commit_subject_target ({target}) in {path} must not exceed "
                         f"commit_subject_max ({limit})")
    return target, limit


def subject_problems(commits, target, limit):
    """(warnings, failures) for (sha, subject) pairs: over `target`, and over `limit`."""
    warnings, failures = [], []
    for sha, subject in commits:
        entry = f"{sha[:12]}: {subject} ({len(subject)} chars)"
        if len(subject) > limit:
            failures.append(entry)
        elif len(subject) > target:
            warnings.append(entry)
    return warnings, failures


def body_limits(path=CONFIG):
    """(max, enforce) from the config at `path`; (72, False) when the file or a key is absent.

    `commit_body_max` must be a positive integer and `commit_body_enforce` a boolean;
    otherwise ValueError naming the key.
    """
    config = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    limit = config.get("commit_body_max", DEFAULT_BODY_MAX)
    if type(limit) is not int or limit < 1:
        raise ValueError(f"commit_body_max in {path} must be a positive integer, not {limit!r}")
    enforce = config.get("commit_body_enforce", False)
    if type(enforce) is not bool:
        raise ValueError(f"commit_body_enforce in {path} must be true or false, "
                         f"not {enforce!r}")
    return limit, enforce


def display_width(text):
    """The terminal columns `text` takes: 2 for an East Asian wide or fullwidth character, 0 for a
    combining character, 1 for any other, East Asian ambiguous included, as a terminal outside a
    CJK locale shows it (#915)."""
    return sum(0 if unicodedata.combining(char)
               else 2 if unicodedata.east_asian_width(char) in ("W", "F") else 1
               for char in text)


def body_problems(commits, limit):
    """`<sha>: line <n>: <text> (<width> chars)` for each body line of (sha, message) over `limit`.

    Line 1 is the subject, which the subject rule checks. The width is in terminal columns
    (`display_width`); a line whose width differs from its character count reports
    `(<width> columns)`. A line that cannot wrap is exempt: one token with no whitespace (a bare
    URL, a long path), an indented code line, and a fence line or a line inside a closed fence
    (`commit_fenced_lines`). A fence that never closes exempts nothing, so a stray fence line
    cannot hide the prose after it (#915).
    """
    found = []
    for sha, message in commits:
        body = "\n".join(message.splitlines()[1:])
        for number, (line, kind) in enumerate(commit_fenced_lines(body), start=2):
            width = display_width(line)
            if (kind in ("fence", "code") or width <= limit
                    or line.startswith(("    ", "\t")) or len(line.split()) == 1):
                continue
            unit = "chars" if width == len(line) else "columns"
            found.append(f"{sha[:12]}: line {number}: {line} ({width} {unit})")
    return found


def patched_release(head, tags=()):
    """`vX.Y.Z`, the release a `hotfix/X.Y.Z+1-<slug>` branch patches, or None.

    The release is the latest of `tags` (the `v*` tag list) below the hotfix's version when the
    hotfix version follows it, as the Hotfix Route row requires (template ADR 0043): after
    `v0.26.45.1`, `hotfix/0.26.46-<slug>` patches `v0.26.45.1` (#629). Without such a tag it is
    the version before the hotfix's own. A four-part version is a micro segment of a
    calendar-versioned release (#613): `hotfix/X.Y.Z.1-<slug>` patches `vX.Y.Z`, and
    `hotfix/X.Y.Z.N-<slug>` patches `vX.Y.Z.(N-1)`. None also for a hotfix version whose last
    number is 0, which patches no release; the Hotfix Route row fails that branch.
    """
    version = hotfix_version(head)
    if version is None or version[-1] == 0:
        return None
    released = latest_release(tag for tag in tags
                              if (latest_release([tag]) or version) < version)
    if released is not None and version in next_hotfix_versions(released):
        return "v" + ".".join(map(str, released))
    if len(version) == 4 and version[3] == 1:
        return "v" + ".".join(map(str, version[:3]))
    return "v" + ".".join(map(str, version[:-1] + (version[-1] - 1,)))


def commit_fenced_lines(body):
    """Each line of a commit body with where it stands: "text" outside code fences, "fence"
    for an opening or closing fence line, "code" inside a closed fence, and "open" for the lines
    of a fence that is never closed, its opening line included.

    A commit body is plain text, which GitHub shows as written, not as Markdown, so it has no
    HTML block or list item to place a fence in: a fence is the opener `fences.FENCE` matches,
    the one fence pattern, closed by the same character, at least as many, and nothing after.
    """
    lines, fence, opened = [], None, 0
    for line in (body or "").splitlines():
        marker = fences.FENCE.match(line)
        if fence is not None:
            if marker and marker.group(2)[0] == fence[0] and len(marker.group(2)) >= len(fence) \
                    and not marker.group(3).strip():
                fence = None
                lines.append((line, "fence"))
            else:
                lines.append((line, "code"))
        elif marker:
            fence, opened = marker.group(2), len(lines)
            lines.append((line, "fence"))
        else:
            lines.append((line, "text"))
    if fence is not None:
        lines[opened:] = [(line, "open") for line, _ in lines[opened:]]
    return lines


def _kept(reader, lines):
    """The indices of `lines` that `reader` (a reader of `scripts/lib/fences.py`) returns.

    Each line is tagged with its index in binary, as spaces and tabs after its text: a fence
    reader treats trailing spaces and tabs alike on every line it reads (a fence's info string,
    a closing fence, a blank line), so the tags change no decision and name each line it keeps.
    A reading that differs from the untagged one raises RuntimeError rather than misplace a line.
    """
    width = max(len(lines) - 1, 1).bit_length()
    tagged = [line + format(at, f"0{width}b").translate(LINE_TAG) for at, line in enumerate(lines)]
    kept = [int(line[-width:].translate(LINE_UNTAG), 2) for line in reader("\n".join(tagged))]
    if [lines[at] for at in kept] != reader("\n".join(lines)):
        raise RuntimeError(f"the line tags changed what {reader.__name__} reads")
    return set(kept)


def fenced_lines(body):
    """Each line of a PR body with where it stands, read with `scripts/lib/fences.py` (#1503).

    "text" is a line GitHub surely shows outside code (`fences.strict_lines`): the only kind a
    caller reads, since each caller is satisfied by what it reads (a section heading, an
    evidence row, an Outside Owns entry, a reproduction section), so a line GitHub may hide
    must not count. "code" is a line inside a closed fence GitHub surely shows as code (one
    `fences.unfenced_lines` skips), "fence" that fence's opening or closing line (and a line
    inside it that looks like one, which is then not counted as code), and "hidden" any other
    line: one inside an HTML block or comment, or a fence the reader is unsure of.

    A caller opens a section only at a heading on a "text" line, but ends it at a heading on
    any line in SHOWN, "text" or "hidden": what GitHub may show under that next heading does
    not belong to the section before it.
    """
    lines = fences.LINE_END.split(body or "")
    text, shown = _kept(fences.strict_lines, lines), _kept(fences.unfenced_lines, lines)
    kinds = []
    for at, line in enumerate(lines):
        if at in text and at in shown:
            kinds.append((line, "text"))
        elif at in shown or at in text:
            kinds.append((line, "hidden"))
        else:
            kinds.append((line, "fence" if fences.FENCE.match(line) else "code"))
    return kinds


def reproduction_problem(body, tag):
    """Why a hotfix PR body does not show its defect on `tag`, or None (#612).

    The body needs a `## Reproduces on <tag>` heading outside a code fence, and under it, before
    the next `#` or `##` heading, fenced lines holding the command and its failing output: at
    least two non-blank lines inside closed fences. The check is mechanical; the Reviewer runs
    the command on a checkout of the tag (`agent-delivery` Section 3).
    """
    found, fenced = None, 0
    for line, kind in fenced_lines(body):
        if kind == "code":
            if found is not None and line.strip():
                fenced += 1
        elif kind not in SHOWN:
            continue
        elif found is not None and HEADING.match(line):
            break
        elif found is None and kind == "text" and REPRODUCES_HEADING.match(line):
            found = REPRODUCES_HEADING.match(line).group(1)
    why = ("a hotfix is for a defect in the released version, so its PR shows the defect on the "
           "tag it patches (template ADR 0043, #612); a defect that does not reproduce there is "
           "fixed in dev by the pressing-issue protocol (git-orchestration Section 4, item 6)")
    if found is None:
        return (f"the hotfix PR body has no `## Reproduces on {tag}` section: {why}. Add it "
                f"with the command and its failing output on {tag}, each in a fenced block")
    if found != tag:
        return (f"the hotfix PR body's section names {found}, but this hotfix patches {tag}: "
                f"name it `## Reproduces on {tag}` and show the defect on that tag ({why})")
    if fenced < 2:
        return (f"the `## Reproduces on {tag}` section holds no fenced block with the command "
                f"and its failing output on {tag} (at least two lines inside a closed ``` or ~~~ "
                f"fence): {why}")
    return None


def release_base_problem(head_ref, missing):
    """Why a release PR into `main` cannot go ahead, or None (template ADR 0043 decision 5).

    `missing` lists the non-merge commits (`<sha> <subject>`) that `main` holds and the PR's
    head lacks. A release PR's own merge commit stays on `main` only, so merges are not counted.
    """
    if not missing:
        return None
    shown = "\n".join(missing[:SHOWN_COMMITS])
    more = f"\n... and {len(missing) - SHOWN_COMMITS} more" if len(missing) > SHOWN_COMMITS else ""
    return (f"{RELEASE_BASE} holds {len(missing)} commit(s) that {head_ref or 'the head'} lacks, "
            "so a released hotfix has not been brought back: open the back-merge PR from main "
            "into dev at once and have the maintainer merge it with a merge commit, then update "
            "this release PR (template ADR 0043 decision 5, #612):\n" + shown + more)


def pipeline_parity_problem(base_tip, dev, paths):
    """Why a hotfix's release pipeline differs from `dev`'s, or None (#620, a warning).

    It names the files under `paths` that differ between `base_tip` and `dev`, and the commits
    `git log <base_tip>..<dev> -- <paths>` lists.
    """
    changed = subprocess.run(["git", "diff", "--name-only", base_tip, dev, "--", *paths],
                             capture_output=True, text=True, check=True).stdout.split()
    if not changed:
        return None
    commits = subprocess.run(["git", "log", "--format=%h %s", "--abbrev=12",
                              f"{base_tip}..{dev}", "--", *paths],
                             capture_output=True, text=True, check=True).stdout.splitlines()
    shown = "\n".join(commits[:SHOWN_COMMITS])
    more = f"\n... and {len(commits) - SHOWN_COMMITS} more" if len(commits) > SHOWN_COMMITS else ""
    return (f"Pipeline Parity: {dev} changed release pipeline files since {RELEASE_BASE}: "
            f"{', '.join(changed)}. This hotfix is published by the pipeline of its tag, the "
            f"one on {RELEASE_BASE}, not {dev}'s (template ADR 0043): port what the hotfix needs "
            "into this PR, which is its release PR and may carry them, or say in the PR body "
            "why not. Run the Release workflow's dry run on the hotfix branch and put its tag "
            "message and Release title in the body (git-orchestration Section 9, Hotfix Lane)"
            + (":\n" + shown + more if commits else ""))


def dev_ref():
    """The first of DEV_REFS that names a commit, or None."""
    for ref in DEV_REFS:
        result = subprocess.run(["git", "rev-parse", "--verify", "-q", f"{ref}^{{commit}}"],
                                capture_output=True, text=True, check=False)
        if result.returncode == 0:
            return ref
    return None


def head_case_problem(head):
    """Why a head branch differs only in case from a push-covered name, or None."""
    folded = head.casefold()
    if (head in LONG_LIVED or head.startswith(PUSH_COVERED_PREFIX)
            or not (folded in LONG_LIVED or folded.startswith(PUSH_COVERED_PREFIX))):
        return None
    return (f"Head branch {head} differs only in case from a name the push filter of ci.yml "
            f"covers ({', '.join(LONG_LIVED)}, {PUSH_COVERED_PREFIX}*): the gate's pull_request "
            "run is skipped and no push run is known to cover it (template ADR 0055). Rename "
            "the branch")


def issue_references(body, repository=None):
    """The issues of this repository (`repository`, `<owner>/<name>` or None) that `body`
    names, in number order: read with `closing.referenced`, the parser the closed-ticket
    reader shares (#1503)."""
    return closing.referenced(body, repository).tickets


def changelog_sections(lines):
    """[(heading, first line index, lines)]: the preamble (heading None), then each `## ` section.

    A section's lines start with its own heading line; the heading is the line without trailing
    whitespace.
    """
    sections = [(None, 0, [])]
    for index, line in enumerate(lines):
        if line.startswith("## "):
            sections.append((line.rstrip(), index, []))
        sections[-1][2].append(line)
    return sections


def first_difference(old, new, old_start, new_start, heading):
    """Name the first line added or removed between two line lists, as part of `heading`."""
    place = f"in section {heading!r}" if heading is not None else "before the first section"
    for tag, i1, _, j1, j2 in difflib.SequenceMatcher(None, old, new,
                                                      autojunk=False).get_opcodes():
        if tag == "equal":
            continue
        if j1 < j2:
            return f"adds CHANGELOG.md line {new_start + j1 + 1}, {place}: {new[j1]!r}"
        return (f"removes CHANGELOG.md line {old_start + i1 + 1} of the base, {place}: "
                f"{old[i1]!r}")
    return None


def changelog_section_problem(base_text, head_text):
    """The first line a changelog PR adds or removes outside `## [Unreleased]`, or None (#460).

    The rule is positive: the `## ` headings of the head are those of the base, in the same
    order, and every section but the one `## [Unreleased]` (the preamble included) is unchanged.
    A heading line is a change to the headings, not to the section it opens, so adding, removing,
    or moving `## [Unreleased]` fails. The one exception is a base with no `## [Unreleased]` whose
    head adds exactly one, as its first `## ` heading. An added line is numbered in the head's
    CHANGELOG.md, a removed one in the base's, each with its `## ` section in that file.
    """
    old, new = base_text.splitlines(), head_text.splitlines()
    old_sections, new_sections = changelog_sections(old), changelog_sections(new)
    old_headings = [(line, index) for index, line in enumerate(old) if line.startswith("## ")]
    new_headings = [(line, index) for index, line in enumerate(new) if line.startswith("## ")]
    if (new_headings and new_headings[0][0].rstrip() == UNRELEASED
            and all(line.rstrip() != UNRELEASED for line, _ in old_headings)
            and [line for line, _ in new_headings[1:]] == [line for line, _ in old_headings]):
        # The first `## [Unreleased]` of a changelog: compare the rest section by section.
        new_sections = [new_sections[0]] + new_sections[2:]
    else:
        old_lines, new_lines = [line for line, _ in old_headings], [line for line, _ in
                                                                   new_headings]
        for tag, i1, _, j1, j2 in difflib.SequenceMatcher(None, old_lines, new_lines,
                                                          autojunk=False).get_opcodes():
            if tag == "equal":
                continue
            line, index = new_headings[j1] if j1 < j2 else old_headings[i1]
            verb, where = (("adds", f"line {index + 1}") if j1 < j2
                           else ("removes", f"line {index + 1} of the base"))
            return f"{verb} CHANGELOG.md {where}, in section {line.rstrip()!r}: {line!r}"
    for (heading, old_start, old_part), (_, new_start, new_part) in zip(old_sections,
                                                                        new_sections):
        if heading != UNRELEASED and old_part != new_part:
            return first_difference(old_part, new_part, old_start, new_start, heading)
    unreleased = [index for line, index in new_headings if line.rstrip() == UNRELEASED]
    if len(unreleased) > 1:
        return (f"keeps CHANGELOG.md line {unreleased[1] + 1}, a second {UNRELEASED} heading: "
                f"{new[unreleased[1]]!r}")
    return None


def highlights_problem(text, config=CONFIG):
    """Whether the `## [Unreleased]` section of a changelog `text` has a `### Highlights` line,
    and the reason `release_notes.py <version> --unreleased` refuses its block, or None (#1463).

    The check is the script's own, by import: the block is the section's first `###` heading,
    not empty, and within the `release_notes_max_*` limits of `config` (template ADR 0039), a
    limit that cannot be used failing too. With `--unreleased` the version names only the
    notes' links, so the check needs none. A changelog without the section, or a section
    without the line, has no block: the state between releases."""
    # Imported here: only a PR that changes CHANGELOG.md needs it, so the scripts that import
    # this module for its helpers (sprint_integrate.py, rebase_ticket.py) do not load it.
    import release_notes
    try:
        body = release_notes.changelog_section(text, UNRELEASED_LABEL).splitlines()
    except ValueError:
        return False, None
    if not any(line.rstrip() == HIGHLIGHTS_HEADING for line in body):
        return False, None
    try:
        limits = release_notes.configured_limits(config)
        release_notes.check_highlights(release_notes.highlights(body, UNRELEASED_LABEL),
                                       UNRELEASED_LABEL, limits)
    except ValueError as error:
        return True, str(error)
    return True, None


def file_at(commit, path):
    """The text of `path` at `commit`, or None when the commit has no such file."""
    if subprocess.run(["git", "cat-file", "-e", f"{commit}:{path}"], capture_output=True,
                      check=False).returncode != 0:
        return None
    # text=True reads CRLF as LF on purpose: converting a whole file's line endings changes no
    # rendered text, so it does not count as a change to a released section (#460).
    return subprocess.run(["git", "show", f"{commit}:{path}"], capture_output=True, text=True,
                          check=True).stdout


def adr_back_links(text):
    """{(line number, line, link target)} of the `Amended by` and `Superseded by` links in `text`."""
    links = set()
    for number, line in enumerate((text or "").splitlines(), 1):
        if ADR_BACK_LINK.match(line):
            links.update((number, line.rstrip(), target)
                         for target in MARKDOWN_LINK.findall(line))
    return links


def adr_status(text):
    """The first `**Status**` value of an ADR's text, or None when it has no such line."""
    for line in (text or "").splitlines():
        match = ADR_STATUS.match(line)
        if match:
            return match.group(1)
    return None


def changed_adrs(fork, head):
    """The ADR files added or changed between `fork` and `head`."""
    names = subprocess.run(["git", "diff", "--name-only", "--diff-filter=AMR", fork, head, "--",
                            *ADR_DIRECTORIES], capture_output=True, text=True,
                           check=True).stdout.splitlines()
    return [name for name in names
            if posixpath.dirname(name) in ADR_DIRECTORIES
            and ADR_FILE.fullmatch(posixpath.basename(name))]


def renamed_from(fork, head):
    """{new path: old path} of the ADR files that git detects as renamed between `fork` and `head`."""
    lines = subprocess.run(["git", "diff", "--name-status", "-M", "--diff-filter=R", fork, head,
                            "--", *ADR_DIRECTORIES], capture_output=True, text=True,
                           check=True).stdout.splitlines()
    pairs = (line.split("\t") for line in lines)
    return {fields[2]: fields[1] for fields in pairs if len(fields) == 3}


def adr_link_problems(fork, head, paths):
    """One line per link the PR adds to an ADR that names an ADR not Accepted at `head`.

    A link is added when the file at `fork` links no such target from an `Amended by` or
    `Superseded by` line; the target resolves against the ADR's own directory. A renamed file
    is compared with its text before the rename, so only links whose text is new count as added.
    """
    problems = []
    renamed = renamed_from(fork, head)
    for path in paths:
        before = {target for _, _, target in
                  adr_back_links(file_at(fork, renamed.get(path, path)))}
        for number, line, target in sorted(adr_back_links(file_at(head, path))):
            if target in before:
                continue
            if URL_SCHEME.match(target):
                problems.append(f"{path}:{number}: {line!r} links {target}, an unsupported link "
                                "form: link the ADR file by a relative path")
                continue
            if not target.endswith(".md"):
                continue
            linked = posixpath.normpath(posixpath.join(posixpath.dirname(path), target))
            text = file_at(head, linked)
            status = adr_status(text)
            if text is None:
                problems.append(f"{path}:{number}: {line!r} links {linked}, which does not exist "
                                "at the PR head")
            elif status is None or not status.startswith("Accepted"):
                found = "no **Status** line" if status is None else f"**Status** {status!r}"
                problems.append(f"{path}:{number}: {line!r} links {linked}, which has {found} "
                                "at the PR head, not Accepted")
    return problems


def current_branch():
    """The checked-out branch name, or "" when HEAD is detached."""
    result = subprocess.run(["git", "symbolic-ref", "--short", "-q", "HEAD"],
                            capture_output=True, text=True, check=False)
    return result.stdout.strip() if result.returncode == 0 else ""


def release_tags():
    """The repository's tags named `v*`; `scripts/lib/branches.py` keeps the `vX.Y.Z` ones."""
    return subprocess.run(["git", "tag", "--list", "v*"], capture_output=True, text=True,
                          check=True).stdout.split()


def git_log(fmt, base, head, *options):
    result = subprocess.run(["git", "log", *options, f"--format={fmt}", f"{base}..{head}"],
                            capture_output=True, text=True, check=True)
    return result.stdout


def pull_request_text(env, timeout=API_TIMEOUT):
    """(title, body) of the PR as it is now, or PR_TITLE and PR_BODY from `env`.

    The API is read only when PR_NUMBER, GITHUB_TOKEN, and GITHUB_REPOSITORY are all set; an
    invalid value or any API error prints a warning and returns the environment's text.
    """
    title, body = env.get("PR_TITLE", ""), env.get("PR_BODY", "")
    number, token = env.get("PR_NUMBER", ""), env.get("GITHUB_TOKEN", "")
    repo = env.get("GITHUB_REPOSITORY", "")
    if not (number and token and repo):
        return title, body
    if not PR_NUMBER.fullmatch(number) or not REPOSITORY.fullmatch(repo):
        print("::warning::PR_NUMBER or GITHUB_REPOSITORY is not valid; checking PR_TITLE and "
              "PR_BODY from the event instead")
        return title, body
    api = env.get("GITHUB_API_URL", "https://api.github.com").rstrip("/")
    if not token_url(api):
        print("::warning::GITHUB_API_URL is not an https URL with a host and no user information; "
              "the token is not sent, checking PR_TITLE and PR_BODY from the event instead")
        return title, body
    if not TOKEN.fullmatch(token):
        print("::warning::GITHUB_TOKEN has a character that is not allowed in a header; it is not "
              "sent, checking PR_TITLE and PR_BODY from the event instead")
        return title, body
    request = urllib.request.Request(f"{api}/repos/{repo}/pulls/{number}", headers={
        "Accept": "application/vnd.github+json", "Authorization": f"Bearer {token}",
        "X-GitHub-Api-Version": "2022-11-28"})
    try:
        opener = urllib.request.build_opener(RefuseRedirects)
        with opener.open(request, timeout=timeout) as response:
            data = json.loads(response.read().decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("the response is not a JSON object")
        current_title, current_body = data["title"], data.get("body") or ""
        if type(current_title) is not str or type(current_body) is not str:
            raise ValueError("the title or body is not text")
    except (OSError, ValueError, KeyError, RecursionError, http.client.HTTPException) as error:
        if isinstance(error, urllib.error.HTTPError):
            error.close()  # a refused redirect still holds the 3xx response open
        reason = str(error).replace(token, "***")
        print(f"::warning::Could not read PR #{number} from the API ({type(error).__name__}: "
              f"{reason}); checking PR_TITLE and PR_BODY from the event instead")
        return title, body
    return current_title, current_body


def _api_json(api, path, token, timeout):
    """GET `path` under `api` with the token, refusing redirects; the decoded JSON."""
    request = urllib.request.Request(f"{api}{path}", headers={
        "Accept": "application/vnd.github+json", "Authorization": f"Bearer {token}",
        "X-GitHub-Api-Version": "2022-11-28"})
    opener = urllib.request.build_opener(RefuseRedirects)
    with opener.open(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def same_head_pull_requests(env, timeout=API_TIMEOUT):
    """The numbers of the other open PRs from this PR's head branch (#616), or None when the API
    is not read.

    It reads the API under the same conditions as pull_request_text, which warns about a missing
    or unsafe value, so here such a value only returns None. An API error or an unexpected
    response prints a warning, without the token, and returns None.
    """
    number, token = env.get("PR_NUMBER", ""), env.get("GITHUB_TOKEN", "")
    repo = env.get("GITHUB_REPOSITORY", "")
    api = env.get("GITHUB_API_URL", "https://api.github.com").rstrip("/")
    if not (number and token and repo and PR_NUMBER.fullmatch(number)
            and REPOSITORY.fullmatch(repo) and TOKEN.fullmatch(token) and token_url(api)):
        return None
    try:
        label = _api_json(api, f"/repos/{repo}/pulls/{number}", token, timeout)["head"]["label"]
        if type(label) is not str:
            raise ValueError("the head label is not text")
        query = urllib.parse.urlencode({"state": "open", "head": label, "per_page": 100})
        listed = _api_json(api, f"/repos/{repo}/pulls?{query}", token, timeout)
        if not isinstance(listed, list):
            raise ValueError("the listing is not a JSON array")
        others = sorted(int(pr["number"]) for pr in listed if pr["number"] != int(number))
    except (OSError, ValueError, KeyError, TypeError, RecursionError,
            http.client.HTTPException) as error:
        if isinstance(error, urllib.error.HTTPError):
            error.close()  # a refused redirect still holds the 3xx response open
        reason = str(error).replace(token, "***")
        print(f"::warning::Could not list the open PRs from the head of PR #{number} "
              f"({type(error).__name__}: {reason}); the same head check is skipped")
        return None
    return others


class TicketUnreadable(Exception):
    """The ticket a PR closes could not be read; the message says why, without the token."""


def api_ticket_fetcher(env, timeout=API_TIMEOUT):
    """A function returning an issue's body from the API, or None when the API is not read.

    The API is read under the conditions of pull_request_text: PR_NUMBER, a token safe in a
    header, a valid GITHUB_REPOSITORY, and an https GITHUB_API_URL. The function raises
    TicketUnreadable, without the token, on an API error or an unexpected response (#1164).
    """
    number, token = env.get("PR_NUMBER", ""), env.get("GITHUB_TOKEN", "")
    repo = env.get("GITHUB_REPOSITORY", "")
    api = env.get("GITHUB_API_URL", "https://api.github.com").rstrip("/")
    if not (number and token and repo and PR_NUMBER.fullmatch(number)
            and REPOSITORY.fullmatch(repo) and TOKEN.fullmatch(token) and token_url(api)):
        return None

    def fetch(issue):
        try:
            data = _api_json(api, f"/repos/{repo}/issues/{int(issue)}", token, timeout)
            if not isinstance(data, dict):
                raise ValueError("the response is not a JSON object")
            body = data.get("body") or ""
            if type(body) is not str:
                raise ValueError("the body is not text")
        except (OSError, ValueError, KeyError, TypeError, RecursionError,
                http.client.HTTPException) as error:
            if isinstance(error, urllib.error.HTTPError):
                error.close()  # a refused redirect still holds the 3xx response open
            reason = str(error).replace(token, "***")
            raise TicketUnreadable(f"{type(error).__name__}: {reason}") from None
        return body
    return fetch


def gh_ticket_fetcher(timeout=GH_TIMEOUT):
    """A function returning an issue's body through `gh issue view`, for a local run (#1164).

    It raises TicketUnreadable when gh is missing, fails, times out, or prints no body.
    """
    def fetch(issue):
        command = ["gh", "issue", "view", str(int(issue)), "--json", "body"]
        try:
            result = subprocess.run(command, capture_output=True, text=True, timeout=timeout,
                                    check=False)
        except (OSError, subprocess.TimeoutExpired) as error:
            raise TicketUnreadable(f"`{' '.join(command[:4])}`: {error}") from None
        if result.returncode != 0:
            raise TicketUnreadable(f"`{' '.join(command[:4])}` exited {result.returncode}: "
                                   f"{result.stderr.strip()}")
        try:
            body = json.loads(result.stdout).get("body") or ""
        except (ValueError, AttributeError) as error:
            raise TicketUnreadable(f"`{' '.join(command[:4])}` printed no issue: "
                                   f"{error}") from None
        if type(body) is not str:
            raise TicketUnreadable(f"`{' '.join(command[:4])}` printed a body that is not text")
        return body
    return fetch


def names_section(entry, level, text):
    """True when a heading of `level` and `text` is the `## <entry>` heading, or starts with
    it followed by more words (`## Verification & Empirical Evidence` for `Verification`)."""
    return level == 2 and text.startswith(entry) and (
        len(text) == len(entry) or not text[len(entry)].isalnum())


def table_cells(line):
    """The cells of a Markdown table row, split on unescaped `|`, the outer pipes dropped."""
    text = line.strip()
    if text.startswith("|"):
        text = text[1:]
    if text.endswith("|") and not text.endswith("\\|"):
        text = text[:-1]
    return [cell.strip() for cell in TABLE_CELL_SEPARATOR.split(text)]


def bare(cell):
    """A cell without its surrounding bold or code marks: `**AC1**` reads as AC1."""
    return cell.strip().strip("*`").strip()


def evidence_rows(body):
    """The data rows of the body's evidence block as (line, cells), or None when it has none.

    The block is the first table outside code fences, in the `## Verification` section, whose
    header row is EVIDENCE_HEADER (ignoring case); its rows end at the first line that is not
    a table row.
    """
    section, rows, state = False, None, None
    for line, kind in fenced_lines(body):
        heading = BODY_HEADING.match(line) if kind in SHOWN else None
        if heading and len(heading.group(1)) <= 2:
            if state is not None:
                break
            section = kind == "text" and names_section(
                EVIDENCE_SECTION, len(heading.group(1)), (heading.group(2) or "").strip())
            continue
        if not section:
            continue
        is_row = kind == "text" and line.strip().startswith("|")
        if state is None:
            if is_row and [bare(c).casefold() for c in table_cells(line)] == [
                    h.casefold() for h in EVIDENCE_HEADER]:
                state, rows = "delimiter", []
        elif state == "delimiter" and is_row:
            state = "rows"
        elif state == "rows" and is_row:
            rows.append((line.strip(), table_cells(line)))
        else:
            break
    return rows


def row_gaps(kind, cells):
    """What an evidence row for a criterion of `kind` lacks, as a phrase, or None."""
    if len(cells) != len(EVIDENCE_HEADER):
        return f"has {len(cells)} cells, not the {len(EVIDENCE_HEADER)} cells of the header"
    test, red, command = (bare(cell) for cell in cells[1:])

    def empty(value):
        return value.casefold() in EMPTY_CELLS

    if test.casefold() == DOC_CELL:
        if kind != acceptance.DOC:
            return ("is a doc row, but the criterion is tested: its row needs a test id, a red "
                    "commit and a command")
        gaps = [what for what, value in (("the file", red), ("the quoted line", command))
                if empty(value)]
        return "lacks " + " and ".join(gaps) if gaps else None
    gaps = [what for what, missing in (
        ("a test id", empty(test)),
        ("a red commit SHA of 7 to 40 hex characters", not RED_COMMIT.fullmatch(red)),
        ("a command", empty(command))) if missing]
    return "lacks " + ", ".join(gaps) if gaps else None


def red_commit_gap(red, commits):
    """Why the red commit `red` names no single one of the PR's `commits`, or None (#1661).

    `red` names a commit when it is a prefix of its SHA, ignoring case. A rebase gives every
    commit a new SHA, so a row written before it names a commit that is no longer in the PR.
    """
    prefix = red.casefold()
    found = sum(1 for sha in commits if sha.casefold().startswith(prefix))
    if found == 0:
        return (f"names red commit {red}, which is not in the PR: name the PR's commit that "
                "adds the failing test (after a rebase, its new SHA, which "
                "`scripts/rebase_ticket.py` prints)")
    if found > 1:
        return (f"names red commit {red}, which is a prefix of {found} commits of the PR: "
                "write a longer SHA")
    return None


def evidence_problems(ticket, criteria, rows, commits=None):
    """One message per criterion of `ticket` without an evidence row, and per row that names
    no criterion id, an id the ticket lacks, or lacks what its kind needs (#1164). With the
    PR's `commits` (full SHAs), a test row's red commit must name one of them (#1661)."""
    kinds = {}
    for criterion in criteria:
        kinds.setdefault(criterion.id, criterion.kind)
    problems, answered = [], set()
    for line, cells in rows or ():
        name = bare(cells[0])
        if not CRITERION_CELL.fullmatch(name):
            problems.append(f"the evidence row {line!r} names no criterion id: start it with "
                            "the `AC<n>` id it answers")
            continue
        answered.add(name)
        if name not in kinds:
            problems.append(f"the evidence row {line!r} names {name}, which ticket #{ticket} "
                            f"lacks: answer only its criteria ({', '.join(kinds)})")
            continue
        gaps = row_gaps(kinds[name], cells)
        if not gaps and commits is not None and bare(cells[1]).casefold() != DOC_CELL:
            gaps = red_commit_gap(bare(cells[2]), commits)
        if gaps:
            problems.append(f"the evidence row for {name} {gaps}: {line!r}")
    problems += [f"{name} has no evidence row: {EVIDENCE_HINT}"
                 for name in kinds if name not in answered]
    return problems


def foreign_problem(foreign):
    """The failure for closing references to another repository (#1337), or None."""
    if not foreign:
        return None
    return (f"the body closes {', '.join(foreign)} in another repository, whose criteria and "
            "`**Owns**:` line neither this check nor the merge helper can read: close a ticket "
            "of this repository and name the other with `Refs`")


def reading_once(fetch):
    """`fetch` with each ticket read once: the rows that read a ticket share its body, or
    the TicketUnreadable that reading it raised."""
    read = {}

    def fetch_once(number):
        if number not in read:
            try:
                read[number] = (fetch(number), None)
            except TicketUnreadable as error:
                read[number] = (None, error)
        body, error = read[number]
        if error is not None:
            raise error
        return body
    return fetch_once


def changed_paths(fork, head):
    """Every path the PR adds, changes or removes between `fork` and `head`; a rename counts
    as its old path removed and its new path added."""
    names = subprocess.run(["git", "diff", "--name-only", "--no-renames", "-z", fork, head],
                           capture_output=True, text=True, check=True).stdout
    return [name for name in names.split("\0") if name]


def outside_owns_entries(body):
    """(items with a reason, items without one) of the body's `## Outside Owns` section.

    An entry is a list item outside code fences that starts with a path in backticks, as
    OUTSIDE_OWNS_FORM shows; its reason is the text after the path, and one without a letter
    or digit is no reason. The path reads as an item of the `**Owns**:` line does: a file, a
    directory with a trailing `/`, or a glob.
    """
    reasoned, bare_entries, inside = [], [], False
    for line, kind in fenced_lines(body):
        if kind not in SHOWN:
            continue
        heading = BODY_HEADING.match(line)
        if heading and len(heading.group(1)) <= 2:
            inside = kind == "text" and len(heading.group(1)) == 2 and (
                heading.group(2) or "").strip() == OUTSIDE_OWNS_SECTION
            continue
        entry = OUTSIDE_OWNS_ENTRY.match(line) if inside and kind == "text" else None
        if not entry:
            continue
        try:
            path = owns.normalize_own_path(entry.group(1))
        except ValueError:
            continue
        has_reason = any(character.isalnum() for character in entry.group(2))
        (reasoned if has_reason else bare_entries).append({"path": path})
    return reasoned, bare_entries


def ticket_ownership(body, base_ref, head_ref, fetch, changed, repository=None):
    """(status, detail, warning, message) of the Ticket Ownership row (#964).

    `changed` holds the PR's changed paths. `warning` names each one outside the `**Owns**:`
    lines of the tickets the body closes, generated mirrors left out, unless the body's
    `## Outside Owns` section lists it with a reason; the status is then `Passed (warning)`,
    never a failure. A sprint, changelog, or release PR, a body without a closing reference,
    and closed tickets of which none has a readable line are `Skipped`, with `message` as the
    notice. Without `fetch` the status is None, no row is shown, and `message` is the notice.
    The closed tickets are read with `scripts/lib/closing.py` (#1337); a closing reference to
    another repository is named in the notice, and the Acceptance Evidence row fails on it.
    """
    kind = closing.exempt_kind(base_ref, head_ref)
    if kind:
        return ("Skipped", f"{kind} PR", None, f"skipped: a {kind} PR closes no ticket whose "
                "`**Owns**:` line it stays within; each ticket PR is checked on its own")
    closed = closing.read(body, repository)
    tickets = closed.tickets
    foreign = ([f"{', '.join(closed.foreign)} is in another repository, so its `**Owns**:` "
                "line is not read"] if closed.foreign else [])
    if not tickets:
        if foreign:
            return ("Skipped", "no ticket of this repository", None, "skipped: " + foreign[0])
        return ("Skipped", "no closed ticket", None, "skipped: no `Closes #<ticket>`, so no "
                "ticket's `**Owns**:` line is read")
    if fetch is None:
        named = ", ".join(f"#{n}" for n in tickets)
        return (None, None, None, f"skipped: no token to read ticket {named}, so the row is "
                "not shown; a local run with --body-file reads it with gh")
    items, read, notes = [], [], list(foreign)
    for number in tickets:
        try:
            ticket = fetch(number)
        except TicketUnreadable as error:
            notes.append(f"could not read ticket #{number} ({error})")
            continue
        problem = owns.owns_problem(ticket)
        if problem:
            notes.append(f"ticket #{number} has no readable `**Owns**:` line: {problem}")
            continue
        items += owns.own_items(ticket)
        read.append(number)
    if not read:
        return ("Skipped", "no readable Owns line", None, "skipped: " + "; ".join(notes))
    named = ("ticket " if len(read) == 1 else "tickets ") + ", ".join(f"#{n}" for n in read)
    reasoned, bare_entries = outside_owns_entries(body)
    outside = owns.outside(items, changed)
    listed = [path for path in outside if owns.owns_path(reasoned, path)]
    unlisted = [path + (OUTSIDE_OWNS_BARE if owns.owns_path(bare_entries, path) else "")
                for path in outside if path not in listed]
    detail = f"{', '.join(f'#{n}' for n in read)}: {len(changed)} changed paths, " \
             f"{len(unlisted)} outside Owns"
    if listed:
        detail += f", {len(listed)} listed under ## {OUTSIDE_OWNS_SECTION}"
    warning = None
    if unlisted:
        warning = (f"Ticket Ownership: {len(unlisted)} changed "
                   f"path{'s are' if len(unlisted) > 1 else ' is'} outside the `**Owns**:` "
                   f"line of {named} (template ADR 0064). Keep the change within the ticket's "
                   f"ownership, or list each path with its reason under `## "
                   f"{OUTSIDE_OWNS_SECTION}` in the PR body, one list item each, as "
                   f"{OUTSIDE_OWNS_FORM} (git-orchestration Section 5):\n" + "\n".join(unlisted))
    return ("Passed (warning)" if unlisted else "Passed", detail, warning,
            "; ".join(notes) or None)


def acceptance_evidence(body, base_ref, head_ref, fetch, repository=None, commits=None):
    """(status, detail, problems, message) of the Acceptance Evidence row (#1164).

    A sprint, changelog, or release PR, a body without a closing reference, and a ticket
    without criterion ids pass, with `message` as the note. Without `fetch` the status is
    None, no row is shown, and `message` is the note. Otherwise the evidence block answers the
    criteria of the one closed ticket that has ids, and a closed ticket that cannot be read
    fails the row, naming it, while the readable ones are still checked. The closed tickets
    and the exemption come from `scripts/lib/closing.py`, the merge helper's reader too
    (#1337); a closing reference to another repository (`repository` is this one) fails the
    row, naming it, as the merge helper refuses it. With the PR's `commits`, each red commit
    of the evidence block must name one of them (#1661).
    """
    kind = closing.exempt_kind(base_ref, head_ref)
    if kind:
        return ("Passed", f"{kind} PR", [], f"a {kind} PR answers no ticket criteria; each "
                "ticket PR carries its own evidence")
    closed = closing.read(body, repository)
    tickets, foreign = closed.tickets, foreign_problem(closed.foreign)
    if foreign and not tickets:
        return ("FAILED", f"{', '.join(closed.foreign)} in another repository", [foreign], None)
    if not tickets:
        return ("Passed", "no closed ticket", [], "no `Closes #<ticket>`: a PR that does not "
                "complete its ticket answers no criteria")
    named = ", ".join(f"#{n}" for n in tickets)
    if fetch is None and foreign:
        return ("FAILED", f"{', '.join(closed.foreign)} in another repository", [foreign],
                f"skipped: no token to read ticket {named}")
    if fetch is None:
        return (None, None, [], f"skipped: no token to read ticket {named}, so the row is not "
                "shown; a local run with --body-file reads it with gh")
    criteria, unread, problems = {}, [], [foreign] if foreign else []
    for number in tickets:
        try:
            found = acceptance.parse(fetch(number))
        except TicketUnreadable as error:
            unread.append(number)
            problems.append(f"could not read ticket #{number} ({error}), so its criteria are "
                            "not checked: fix the closing reference, or rerun when it can be "
                            "read; in a private repository the workflow token needs "
                            "`issues: read`")
            continue
        if found:
            criteria[number] = found
    if len(criteria) > 1:
        listed = ", ".join(f"#{n}" for n in criteria)
        problems.append(f"the body closes tickets {listed}, which each have criterion ids: one "
                        "ticket PR closes one ticket; name the others with `Refs #<ticket>`")
        detail = f"{listed} have criterion ids"
    elif criteria:
        (ticket, found), = criteria.items()
        problems += evidence_problems(ticket, found, evidence_rows(body), commits)
        detail = f"#{ticket}: {len({criterion.id for criterion in found})} criteria"
    else:
        detail = f"{named}: no criterion ids"
    if unread:
        detail += "; " + ", ".join(f"#{n}" for n in unread) + " not read"
    if closed.foreign:
        detail += "; " + ", ".join(closed.foreign) + " in another repository"
    if problems:
        return ("FAILED", detail, problems, None)
    return ("Passed", detail, [], None if criteria else (
        f"ticket {named} has no criterion ids" if len(tickets) == 1
        else f"tickets {named} have no criterion ids"))


def merge_base_of(base, head):
    """The commit where `head` left `base`: the PR's own changes start there."""
    return subprocess.run(["git", "merge-base", base, head], capture_output=True, text=True,
                          check=True).stdout.strip()


def merge_base(base):
    """The commit where HEAD left `base` (`git merge-base <base> HEAD`), or None."""
    result = subprocess.run(["git", "merge-base", base, "HEAD"], capture_output=True, text=True,
                            check=False)
    return result.stdout.strip() if result.returncode == 0 else None


def parse_args(argv):
    parser = argparse.ArgumentParser(description="Pull request hygiene checks.")
    parser.add_argument("--local", metavar="BASE",
                        help="check the commits of the current branch since its merge base "
                             "with BASE, before a push; needs no PR, token, or environment")
    parser.add_argument("--title", help="with --local: also check this planned PR title")
    parser.add_argument("--body-file", type=Path,
                        help="with --local: also check this draft PR body")
    parser.add_argument("--head", metavar="BRANCH",
                        help="with --local: the PR's head branch, which the rows judged by "
                             "head and base read (a sprint PR's exemption, the changelog and "
                             "head case rows); default the checked-out branch, none on a "
                             "detached HEAD")
    args = parser.parse_args(argv)
    if args.title is not None and args.local is None:
        parser.error("--title needs --local")
    if args.body_file is not None and args.local is None:
        parser.error("--body-file needs --local")
    if args.head is not None and args.local is None:
        parser.error("--head needs --local")
    return args


def origin_repository():
    """`<owner>/<repo>` of the `origin` remote on GitHub, or None (a local run, #1337)."""
    result = subprocess.run(["git", "remote", "get-url", "origin"], capture_output=True,
                            text=True, check=False)
    return closing.repository_of(result.stdout.strip()) if result.returncode == 0 else None


def main(argv=None, fetch_ticket=None):
    """Run the checks; `fetch_ticket(number)` returns an issue's body or raises
    TicketUnreadable, and defaults to gh in a local run and to the API in CI."""
    args = parse_args(argv)
    env = os.environ
    if args.local is not None:
        base = merge_base(args.local)
        if base is None:
            print(f"::error::'{args.local}' has no merge base with HEAD; pass the branch the "
                  "PR will target, such as the sprint branch or origin/<branch>")
            return 1
        head = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True,
                              check=True).stdout.strip()
        title = args.title
        body = None
        if args.body_file is not None:
            try:
                body = args.body_file.read_text(encoding="utf-8")
            except OSError as error:
                print(f"::error::cannot read --body-file {args.body_file}: {error}")
                return 1
        base_ref = re.sub(r"^(refs/heads/|refs/remotes/[^/]+/|origin/)", "", args.local)
        head_ref = current_branch() if args.head is None else args.head
        repository = origin_repository()
    else:
        title, body = pull_request_text(env)
        base, head = env["BASE_SHA"], env["HEAD_SHA"]
        base_ref = env.get("GITHUB_BASE_REF", "")
        head_ref = env.get("GITHUB_HEAD_REF", "")
        repository = env.get("GITHUB_REPOSITORY", "")
        repository = repository if REPOSITORY.fullmatch(repository) else None
    # The PR author comes only from the event payload (PR_AUTHOR), never in a local run.
    author = None if args.local is not None else env.get("PR_AUTHOR", "")
    if author is not None:
        print(f"PR author: {author or '(not set)'}")
    failures, warnings, rows = [], [], []

    try:
        limits = subject_limits()
    except ValueError as error:
        failures.append(str(error))
        limits = None
    try:
        body_limit = body_limits()
    except ValueError as error:
        failures.append(str(error))
        body_limit = None
    try:
        scopes = allowed_scopes()
    except ValueError as error:
        failures.append(str(error))
        scopes = None
    allowed = ", ".join(scopes or [])
    try:
        pipeline = pipeline_paths()
    except ValueError as error:
        failures.append(str(error))
        pipeline = None
    try:
        exempt = exempt_authors()
    except ValueError as error:
        failures.append(str(error))
        exempt = []
    try:
        sections = body_sections()
    except ValueError as error:
        failures.append(str(error))
        sections = None

    # A local run without --title has no title to check (title is None).
    problems = title_problems(title) if title is not None else []
    status, detail = "FAILED" if problems else "Passed", "Conventional Commits, area scope"
    if title is None:
        status, detail = "Skipped", "no --title given"
    elif is_exempt(author, exempt):
        # A bot appends the directory and the update to its title, so a listed author skips the
        # length only; the type and the scope still apply (#1137, template ADR 0031).
        detail += "; length skipped (exempt author)"
    elif limits and not problems:
        title_warnings, too_long = subject_problems([("PR title", title)], *limits)
        if too_long:
            problems.append(f"The PR title is longer than {limits[1]} characters "
                            f"(commit_subject_max); shorten it:\n{too_long[0]}")
            status = "FAILED"
        elif title_warnings:
            warnings.append(f"The PR title is longer than the {limits[0]}-character target "
                            f"(commit_subject_target):\n{title_warnings[0]}")
            status = "Passed (warning)"
    if title is not None and not problems and scope_problems([title], scopes):
        problems.append(f"PR title '{title}' uses a scope that is not in git_scopes "
                        f"(.agents/config.json). {SCOPE_HINT.format(allowed=allowed)}")
        status = "FAILED"
    failures += problems
    rows.append(("PR Title Format", status, detail))

    aggregate = (base_ref in AGGREGATE_BASES
                 and bool(git_log("%H", base, head, "--merges").strip()))
    subjects = git_log("%s", base, head, "--no-merges").splitlines()
    repeated = [s for s in subjects if repeats_type(s)]
    if repeated:
        failures.append("Commit subjects repeat their type as the scope; name the area changed, or "
                        "omit the scope:\n" + "\n".join(repeated))
    # Commits reached only through a merge's second parent were checked on their own ticket
    # PRs; the commits made on the PR's own branch (its first-parent line) were not.
    own = [tuple(line.split("\t", 1)) for line in
           git_log("%H%x09%s", base, head, *(("--first-parent",) if aggregate else ()),
                   "--no-merges").splitlines()]
    unlisted = [f"{sha[:12]}: {subject}" for sha, subject in own
                if scope_problems([subject], scopes)]
    if unlisted:
        failures.append("Commit subjects use a scope that is not in git_scopes "
                        f"(.agents/config.json). {SCOPE_HINT.format(allowed=allowed)}:\n"
                        + "\n".join(unlisted))
    rows.append(("Commit Scopes", "FAILED" if repeated or unlisted else "Passed",
                 f"{len(subjects)} commit subjects"))
    if aggregate:
        # Sprint and release PRs aggregate merged ticket PRs, whose commits were checked there.
        print("::notice::Commit subject length, body width, and commit identity rules skipped: "
              "the PR's commits include merge commits and the base is dev or main (a sprint or "
              "release PR)")
        rows.append(("Commit Subject Length", "Skipped", "range contains merge commits"))
    elif limits is None:
        rows.append(("Commit Subject Length", "FAILED", "invalid commit subject limits"))
    else:
        target, limit = limits
        commits, skipped = [], []
        for line in git_log("%H%x09%ae%x09%s", base, head, "--no-merges").splitlines():
            sha, email, subject = line.split("\t", 2)
            bot = exempt_commit_author(email, exempt)
            if bot and len(subject) > target:
                # A bot repeats its long title in the commit subject, as it does in the PR
                # title, so a listed author's commit skips the length (#1278, template ADR 0031).
                skipped.append(f"{sha[:12]}: length skipped (exempt author {bot})")
            else:
                commits.append((sha, subject))
        if skipped:
            print("Commit subject length skipped for issue_reference_exempt_authors:\n"
                  + "\n".join(skipped))
        long_warnings, too_long = subject_problems(commits, target, limit)
        if too_long:
            failures.append(f"Commit subjects are longer than {limit} characters "
                            "(commit_subject_max); reword them:\n" + "\n".join(too_long))
        if long_warnings:
            warnings.append(f"Commit subjects are longer than the {target}-character target "
                            "(commit_subject_target):\n" + "\n".join(long_warnings))
        status = "FAILED" if too_long else "Passed (warning)" if long_warnings else "Passed"
        detail = f"target {target}, at most {limit} characters"
        if skipped:
            detail += f"; {len(skipped)} skipped (exempt author)"
        rows.append(("Commit Subject Length", status, detail))

    if aggregate:
        rows.append(("Commit Body Width", "Skipped", "range contains merge commits"))
    elif body_limit is None:
        rows.append(("Commit Body Width", "FAILED", "invalid commit body settings"))
    else:
        width, enforce = body_limit
        messages = [tuple(entry.lstrip("\n").split("\x1f", 1)) for entry in
                    git_log("%H%x1f%B%x1e", base, head, "--no-merges").split("\x1e")
                    if entry.strip()]
        long_lines = body_problems(messages, width)
        if long_lines:
            message = (f"Commit body lines are longer than {width} characters (commit_body_max); "
                       f"wrap the body at {width} columns, leaving a bare URL or code line whole "
                       "(AGENTS.md §8):\n" + "\n".join(long_lines))
            (failures if enforce else warnings).append(message)
        status = ("FAILED" if long_lines and enforce else
                  "Passed (warning)" if long_lines else "Passed")
        rows.append(("Commit Body Width", status,
                     f"at most {width} characters" + (", enforced" if enforce else "")))

    found = attribution_lines(git_log("%B", base, head)) + attribution_lines(body)
    if found:
        failures.append("AI attribution found in the PR's commits or body (AGENTS.md §8):\n"
                        + "\n".join(found))
    rows.append(("AI Attribution", "FAILED" if found else "Passed",
                 "commits" if body is None else "commits and body"))

    if aggregate:
        rows.append(("Commit Identities", "Skipped", "range contains merge commits"))
    else:
        found = ai_identities(git_log("%H%x09%an%x09%ae%x09%cn%x09%ce", base, head))
        if found:
            failures.append("AI commit identities found in the PR's commits (AGENTS.md §8):\n"
                            + "\n".join(found))
        rows.append(("Commit Identities", "FAILED" if found else "Passed",
                     "commit authors and committers"))

    if body is None:
        rows.append(("Issue Reference", "Skipped", "a local run has no PR body"))
    elif is_exempt(author, exempt):
        rows.append(("Issue Reference", "Skipped (exempt author)",
                     f"{author} is in issue_reference_exempt_authors"))
    else:
        named = closing.referenced(body, repository)
        issues = named.tickets
        if not issues:
            foreign = (f" It names {', '.join(named.foreign)} in another repository, which is "
                       "no issue of this one." if named.foreign else "")
            failures.append("The PR body names no issue: add `Closes #<issue>` (or "
                            "`Refs #<issue>` for a PR that does not complete it). Every PR has "
                            "its own issue, tracked under its milestone's sprint." + foreign)
        rows.append(("Issue Reference", "Passed" if issues else "FAILED",
                     ", ".join(f"#{n}" for n in issues) or "none"))

    # Every PR but an exempt author's: the body follows git-orchestration Section 5 (#701). An
    # empty or missing pr_body_sections turns the check off, so it prints no row.
    if sections is None:
        rows.append(("PR Body Sections", "FAILED", "invalid pr_body_sections"))
    elif not sections:
        print("PR Body Sections skipped: pr_body_sections is empty or absent")
    elif body is None:
        rows.append(("PR Body Sections", "Skipped", "a local run has no PR body"))
    elif is_exempt(author, exempt):
        rows.append(("PR Body Sections", "Skipped (exempt author)",
                     f"{author} is in issue_reference_exempt_authors"))
    else:
        problems = body_structure_problems(body, sections)
        if problems:
            failures.append("The PR body does not follow the git-orchestration Section 5 "
                            "structure (pr_body_sections in .agents/config.json); a brief may "
                            "shorten its sections, never rename or replace them:\n"
                            + "\n".join(problems))
        rows.append(("PR Body Sections", "FAILED" if problems else "Passed",
                     ", ".join(f"## {s}" for s in sections)))

    # A ticket PR: each criterion id of the ticket it closes has its evidence row (#1164). The
    # ticket is read with gh in a local run and from the API in CI; a test injects the reader.
    # The Ticket Ownership row below reads the same ticket through the same reader, once.
    if body is not None and not is_exempt(author, exempt):
        if fetch_ticket is None:
            if args.local is None:
                fetch_ticket = api_ticket_fetcher(env)
            elif shutil.which("gh"):
                fetch_ticket = gh_ticket_fetcher()
        if fetch_ticket is not None:
            fetch_ticket = reading_once(fetch_ticket)
    if body is None:
        rows.append(("Acceptance Evidence", "Skipped", "a local run has no PR body"))
    elif is_exempt(author, exempt):
        rows.append(("Acceptance Evidence", "Skipped (exempt author)",
                     f"{author} is in issue_reference_exempt_authors"))
    else:
        # A red commit names one of the PR's commits (#1661): `base..head`, as every row reads.
        status, detail, problems, message = acceptance_evidence(
            body, base_ref, head_ref, fetch_ticket, repository,
            commits=git_log("%H", base, head).split())
        if problems:
            failures.append("The PR body's acceptance evidence does not answer its ticket "
                            "(git-orchestration Section 5, Acceptance evidence):\n"
                            + "\n".join(problems))
        if message:
            print(f"::notice::Acceptance Evidence: {message}")
        # Like Duplicate Head, the row shows only when the ticket could be read or need not be.
        if status is not None:
            rows.append(("Acceptance Evidence", status, detail))

    # A ticket PR: its changed paths stay within the `**Owns**:` line of the ticket it closes
    # (template ADR 0064), or its `## Outside Owns` section gives the reason. A warning, never
    # a failure (#964): whether a path outside ownership is acceptable is the Reviewer's call.
    if body is None:
        rows.append(("Ticket Ownership", "Skipped", "a local run has no PR body"))
    elif is_exempt(author, exempt):
        rows.append(("Ticket Ownership", "Skipped (exempt author)",
                     f"{author} is in issue_reference_exempt_authors"))
    else:
        status, detail, warning, message = ticket_ownership(
            body, base_ref, head_ref, fetch_ticket,
            changed_paths(merge_base_of(base, head), head), repository)
        if warning:
            warnings.append(warning)
        if message:
            print(f"::notice::Ticket Ownership: {message}")
        # Like Acceptance Evidence, the row shows only when the ticket could be read.
        if status is not None:
            rows.append(("Ticket Ownership", status, detail))

    # Every PR: another open PR from the same head is a duplicate record (#616), a warning. A
    # long-lived head opens several PRs by design, such as a release PR and a catch-up PR from
    # `dev`, so it is not checked (#619).
    long_lived = (head_ref in LONG_LIVED or head_ref.startswith("proto/")
                  or head_ref == configured_integration_branch())
    others = None if args.local is not None or long_lived else same_head_pull_requests(env)
    if others:
        listed = ", ".join(f"#{n}" for n in others)
        warnings.append(f"Open PR{'s' if len(others) > 1 else ''} {listed} also "
                        f"come{'' if len(others) > 1 else 's'} from this PR's head branch "
                        f"{head_ref or '(unknown)'}: one piece of work has one PR. Close the "
                        "PR that is replaced and say `Replaces #<n>` in the body of the one "
                        "that stays")
    # Its row shows only when the API was read: a local run or a run without a token has none.
    if others is not None:
        rows.append(("Duplicate Head", "Passed (warning)" if others else "Passed",
                     ", ".join(f"#{n}" for n in others) or "no other open PR"))

    # Only the Integrator's changelog branch: the one backfill PR template ADR 0039 allows to add
    # `### Highlights` to released sections runs on a ticket branch, so it is not checked here.
    if args.local is not None and not head_ref:
        print("Changelog Sections skipped: HEAD is detached, so no branch name is known; check "
              "out the branch to check a sprint changelog PR")
        rows.append(("Changelog Sections", "Skipped", "HEAD is detached: no branch name"))
    elif CHANGELOG_BRANCH.match(head_ref):
        fork = merge_base_of(base, head)
        before = file_at(fork, CHANGELOG_FILE)
        after = file_at(head, CHANGELOG_FILE)
        problem = (None if before is None else
                   changelog_section_problem(before, "" if after is None else after))
        if problem:
            failures.append(f"A sprint changelog PR changes only the {UNRELEASED} section of "
                            f"{CHANGELOG_FILE} (#460); this one {problem}. Move the change "
                            f"under {UNRELEASED}, or into a separate PR")
        rows.append(("Changelog Sections", "FAILED" if problem else "Passed",
                     f"{head_ref}: only {UNRELEASED} changes"))

    # Every PR that changes CHANGELOG.md, a local run on any branch too: its `[Unreleased]`
    # Highlights block passes release_notes.py's check here, not first in the publish run after
    # the release PR merges into `main` (template ADR 0039, #1463).
    fork = merge_base_of(base, head)
    text = (file_at(head, CHANGELOG_FILE) if CHANGELOG_FILE in changed_paths(fork, head)
            else None)
    if text is not None:
        found, problem = highlights_problem(text)
        if problem:
            failures.append(f"The {HIGHLIGHTS_HEADING} block of {UNRELEASED} in "
                            f"{CHANGELOG_FILE} fails the check of `{NOTES_COMMAND}` "
                            f"(template ADR 0039): {problem}. Fix the block before the release "
                            "PR, whose publish run refuses it")
        rows.append(("Release Highlights", "FAILED" if problem else "Passed",
                     f"{HIGHLIGHTS_HEADING} of {UNRELEASED}, release_notes limits"
                     if found else f"no {HIGHLIGHTS_HEADING} in {UNRELEASED}"))

    # Only a hotfix lane branch (template ADR 0043): its base, and a hotfix's patch version.
    if (head_ref.startswith("hotfix/") or HOTFIX_BRANCH.match(head_ref)
            or BACK_MERGE_BRANCH.match(head_ref)):
        if head_ref.startswith("hotfix/") and not HOTFIX_BRANCH.match(head_ref):
            problem = (f"{head_ref} is not a hotfix branch name (template ADR 0043); "
                       "name it hotfix/X.Y.Z-<slug>, or hotfix/X.Y.Z.N-<slug>")
        else:
            problem = hotfix_route_problem(head_ref, base_ref, release_tags())
        if problem:
            failures.append(problem)
        rows.append(("Hotfix Route", "FAILED" if problem else "Passed",
                     f"{head_ref} -> {base_ref or '(no base)'}"))

    # Only a hotfix branch: its body shows the defect on the tag it patches (#612).
    tag = patched_release(head_ref, release_tags()) if hotfix_version(head_ref) else None
    if tag is not None and body is None:
        rows.append(("Hotfix Reproduction", "Skipped", "a local run has no PR body"))
    elif tag is not None:
        problem = reproduction_problem(body, tag)
        if problem:
            failures.append(problem)
        rows.append(("Hotfix Reproduction", "FAILED" if problem else "Passed",
                     f"## Reproduces on {tag}"))

    # Only a release PR into main (any head but a hotfix branch): main holds nothing the head
    # lacks, or a hotfix was not brought back into dev (template ADR 0043 decision 5, #612).
    # A malformed `hotfix/` head is no hotfix branch, so it keeps this row (#613).
    if base_ref == RELEASE_BASE and not HOTFIX_BRANCH.match(head_ref):
        base_tip = args.local if args.local is not None else base
        missing = git_log("%h %s", head, base_tip, "--no-merges", "--abbrev=12").splitlines()
        problem = release_base_problem(head_ref, missing)
        if problem:
            failures.append(problem)
        rows.append(("Release Base", "FAILED" if problem else "Passed",
                     f"{len(missing)} commits on {RELEASE_BASE} that the head lacks"))

    # Only a hotfix PR into main: it is published by the pipeline of its base, so a pipeline
    # file `dev` changed since then is a warning, never a failure: porting is a judgement (#620).
    if base_ref == RELEASE_BASE and HOTFIX_BRANCH.match(head_ref):
        base_tip = args.local if args.local is not None else base
        dev = dev_ref()
        if pipeline is None:
            rows.append(("Pipeline Parity", "FAILED", "invalid release_pipeline_paths"))
        elif dev is None:
            rows.append(("Pipeline Parity", "Skipped", "no dev ref to compare with"))
        else:
            try:
                problem = pipeline_parity_problem(base_tip, dev, pipeline)
            except subprocess.CalledProcessError as error:
                failures.append(f"Pipeline Parity: `{' '.join(error.cmd[:3])}` failed comparing "
                                f"{base_tip} with {dev}: {error.stderr.strip()}")
                rows.append(("Pipeline Parity", "FAILED", f"git {error.cmd[1]} failed"))
            else:
                if problem:
                    warnings.append(problem)
                rows.append(("Pipeline Parity", "Passed (warning)" if problem else "Passed",
                             f"{len(pipeline)} pipeline paths against {dev}"))

    # Every PR: a head the gate's condition skips needs the push run the filter gives it.
    if args.local is not None and not head_ref:
        rows.append(("Head Branch Case", "Skipped", "HEAD is detached: no branch name"))
    else:
        problem = head_case_problem(head_ref)
        if problem:
            failures.append(problem)
        rows.append(("Head Branch Case", "FAILED" if problem else "Passed",
                     head_ref or "(no head)"))

    # Every PR: an `Amended by` or `Superseded by` line is added only when the ADR it links is
    # Accepted, in the PR that accepts it (`adr-management`).
    fork = merge_base_of(base, head)
    adrs = changed_adrs(fork, head)
    problems = adr_link_problems(fork, head, adrs)
    if problems:
        failures.append("An ADR gains an `**Amended by**` or `Superseded by` link to an ADR that "
                        "is not Accepted (adr-management: while the new ADR is Proposed, leave "
                        "the earlier ADR untouched and list the lines to add in the PR body; add "
                        "them in the PR that accepts it):\n" + "\n".join(problems))
    rows.append(("ADR Links", "FAILED" if problems else "Passed",
                 f"{len(adrs)} changed ADR files"))

    summary = env.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as f:
            for check, status, detail in rows:
                f.write(f"| {check} | {status} | {detail} |\n")
    for warning in warnings:
        print(f"::warning::{warning}")
    for failure in failures:
        print(f"::error::{failure}")
    for check, status, _ in rows:
        print(f"{status:7} {check}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
