"""Closed tickets: the one reader of the tickets a PR body closes (#1337).

PR Hygiene (`scripts/pr_checks.py`, its Acceptance Evidence and Ticket Ownership rows) and the
merge helper (`scripts/agent_merge.py`, gate `criteria`) both read a PR's closing references and
decide its exemption through this module, so a PR one check judges is never skipped by the
other. Where the two old readers differed, this one reads more, never less, and fails closed
(the lesson of #1164).

The API, stable for the scripts that import it:

- `read(body, repository)`: the `Closed(tickets, foreign)` of a PR body. A closing reference is
  a closing keyword (`close`, `closes`, `closed`, `fix`, `fixes`, `fixed`, `resolve`, `resolves`,
  `resolved`, any case), then a colon, spaces, or both, then `#<n>`, `GH-<n>`, `<owner>/<repo>#<n>`,
  or an issue URL (`https://<host>/<owner>/<repo>/issues/<n>`). Only code the reader is sure of
  is skipped, as GitHub skips it: a fence CommonMark accepts at the margin, closed by a matching
  fence. Everything else, inline code spans included, is read as text, a little more than
  GitHub reads, never less (see `_text`): quote an example reference in a fenced block.
  `tickets` holds the numbers of this repository, once each, in number order: `#<n>`, `GH-<n>`,
  and a qualified reference or github.com URL whose `<owner>/<repo>` is `repository`, ignoring
  case. `foreign` holds each other reference as `<owner>/<repo>#<n>` (with the host for a URL
  off github.com), sorted: one to another repository, or any qualified reference when
  `repository` is None, since it cannot be matched. A `Closed` is true when it names anything.
- `referenced(body, repository)`: the `Closed(tickets, foreign)` of every reference `read`
  reads and of those after `ref`, `refs`, `references` or `part of`, the keywords of a PR that
  does not complete its issue, read with the same forms, text and repository rule: the PR
  Hygiene Issue Reference row's reader (#1503).
- `repository_of(url)`: `<owner>/<repo>` of a github.com URL (a PR's `url`, an `https`, `ssh`
  or `git@` remote), or None.
- `exempt_kind(base, head)`: `"sprint"`, `"changelog"` or `"release"` for a PR that closes no
  ticket of its own, judged by its head and base together (a head name alone is the author's to
  choose), else None. A sprint PR is a `feat/sprint-<N>-*` head into `dev` or `proto/<name>`; a
  changelog PR is `docs/sprint-<N>-changelog` into `feat/sprint-<N>-*` with the same `<N>`; a
  release PR is `dev` into `main`, or `chore/release-<semver>` into `dev`. Each ticket PR merged
  into the sprint carried its own criteria.
"""
import re
from collections import namedtuple

from .branches import CHANGELOG_BRANCH, PROTOTYPE_BRANCH, SPRINT_BRANCH, SPRINT_ID
from .fences import unfenced_lines

# The keyword's separator reads as the old readers' `\s*:?\s+` did, and also a colon with no
# space after it (`Closes:#7`): more forms, never fewer. `\s` is any Unicode space, more than
# GitHub's. An issue number is ASCII digits, and the keyword and the number stop only at an
# ASCII word character, where Python's Unicode `\b` also stops at any letter or digit: so the
# reader stops wherever either word boundary would, and reads at least as much.
WORD = r"[0-9A-Za-z_]"
SEPARATOR = r"(?:\s*:\s*|\s+)"
CLOSE_WORDS = r"close[sd]?|fix(?:e[sd])?|resolve[sd]?"
# The keywords of a reference that does not close, as the board sync reads them (#1503).
RELATED_WORDS = r"refs?|references|part of"
KEYWORD = rf"(?<!{WORD})(?:{CLOSE_WORDS}){SEPARATOR}"
NAME = r"[A-Za-z0-9_.-]+"
# The reference forms, the one parser `read` and `referenced` share.
TARGET = (r"(?:#(?P<local>[0-9]+)|GH-(?P<gh>[0-9]+)"
          rf"|(?P<repo>{NAME}/{NAME})#(?P<qualified>[0-9]+)"
          rf"|https?://(?P<host>[A-Za-z0-9.-]+)/(?P<owner>{NAME})/(?P<name>{NAME})/issues/"
          rf"(?P<url>[0-9]+))(?!{WORD})")
CLOSING = re.compile(KEYWORD + TARGET, re.IGNORECASE)
REFERENCE = re.compile(rf"(?<!{WORD})(?:{CLOSE_WORDS}|{RELATED_WORDS}){SEPARATOR}" + TARGET,
                       re.IGNORECASE)
GITHUB = "github.com"
GITHUB_URL = re.compile(
    rf"^\s*(?:https?://(?:www\.)?github\.com/|ssh://git@github\.com/|git@github\.com:)"
    rf"(?P<owner>{NAME})/(?P<name>{NAME}?)(?:\.git)?(?:/.*)?\s*$")
RELEASE_BASE = "main"
RELEASE_BUMP_BRANCH = re.compile(r"chore/release-v?[0-9]+\.[0-9]+\.[0-9]+")


class Closed(namedtuple("Closed", ("tickets", "foreign"))):
    """The tickets of this repository a body closes, and its references to any other one."""

    def __bool__(self):
        return bool(self.tickets or self.foreign)


def _text(body):
    """`body` with only the fenced code the reader is sure of removed; the rest is read as text.

    The fences skipped are those of `fences.unfenced_lines`, the one fence reader (#1505). No
    inline code span is skipped (#1337 AC1, amended): how GitHub pairs backticks depends on
    escapes, links, autolinks, HTML and tables, and each partial reading hid a real reference.
    """
    return "\n".join(unfenced_lines(body))


def read(body, repository):
    """The `Closed(tickets, foreign)` of `body`, `repository` being `<owner>/<repo>` or None."""
    return _references(CLOSING, body, repository)


def referenced(body, repository):
    """The `Closed(tickets, foreign)` of every closing, `Refs` or `Part of` reference."""
    return _references(REFERENCE, body, repository)


def _references(pattern, body, repository):
    """The `Closed` of the references `pattern` finds in the text of `body`."""
    own = (repository or "").casefold()
    tickets, foreign = set(), set()
    for found in pattern.finditer(_text(body)):
        number = next(found.group(key) for key in ("local", "gh", "qualified", "url")
                      if found.group(key) is not None)
        if found.group("local") or found.group("gh"):
            tickets.add(int(number))
            continue
        if found.group("repo"):
            target = found.group("repo")
        else:
            host = found.group("host").casefold()
            target = f"{found.group('owner')}/{found.group('name')}"
            if host not in (GITHUB, "www." + GITHUB):
                target = f"{host}/{target}"
        if own and target.casefold() == own:
            tickets.add(int(number))
        else:
            foreign.add(f"{target}#{int(number)}")
    return Closed(sorted(tickets), sorted(foreign))


def repository_of(url):
    """`<owner>/<repo>` of a github.com URL, or None."""
    found = GITHUB_URL.match(url) if isinstance(url, str) else None
    if not found or not found.group("name"):
        return None
    return f"{found.group('owner')}/{found.group('name')}"


def exempt_kind(base, head):
    """"sprint", "changelog" or "release" for a PR that is no ticket PR, else None."""
    base, head = base or "", head or ""
    sprint_base, changelog = SPRINT_ID.match(base), CHANGELOG_BRANCH.match(head)
    if SPRINT_BRANCH.match(head) and (base == "dev" or PROTOTYPE_BRANCH.match(base)):
        return "sprint"
    if sprint_base and changelog and sprint_base.group(1) == changelog.group(1):
        return "changelog"
    if (base == RELEASE_BASE and head == "dev") or (
            base == "dev" and RELEASE_BUMP_BRANCH.fullmatch(head)):
        return "release"
    return None
