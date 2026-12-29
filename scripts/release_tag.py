#!/usr/bin/env python3
"""Check a release tag message against the one release standard (#400, #419, #456).

A release tag message is the title of the milestone the release closes, verbatim:
`M<nn> — <Description> (v<version>)` (template ADR 0041): `M`, a number of at least two digits,
an em dash (U+2014) with one space on each side, a one-line description with no trailing period,
and the release version in parentheses. A pre-release version (`0.1.0-alpha`) is accepted; its
milestone names it in full. A patch release takes its parent milestone's title: the title's
version may be an earlier patch of the same MAJOR.MINOR (`v0.21.0` for tag `v0.21.1`). The old
milestone form `M<nn> <Description> (vX.Y.Z)`, which the board sync still accepts, is not a tag
message, and neither is the retired `release-dash` form `Release vX.Y.Z — <description>`: tags
already pushed in it keep their messages, and only new tags are checked.

A hotfix milestone takes no `M<nn>`, so a hotfix does not consume a planned milestone number
(template ADRs 0019 and 0043, amendments of 2026-11-09, #613): its title, and so its tag message,
is `Hotfix v<version> — <Summary>`, naming the hotfix's own version and no other.

    python3 scripts/release_tag.py <version> ["<message>"] [--milestone "<title>"]

`<version>` is `MAJOR.MINOR.PATCH`, or `MAJOR.MINOR.PATCH.MICRO` in a calendar-versioned project
(`0.26.45.1`, #613), with an optional `-<pre-release>`, with or without a leading `v`. A
four-part version takes no parent milestone's title: each one closes its own milestone. Without `<message>`, the check reads the subject of the local annotated tag `v<version>` (a
tag made but not pushed yet). With `--milestone`, the message must equal the title exactly. The
script reads no config and only reads: it never creates, edits, or pushes a tag.

The maintainer runs it before `git push origin v<version>` when `.agents/config.json →
release_tag_check` is true (default false). Tags made before the pattern was strict are not
checked or retitled (git-orchestration Section 10).

Exit codes: 0 the message matches; 1 it does not, or the tag is missing or lightweight (the
reason is on standard error); 2 usage error.
"""
import argparse
import re
import subprocess
import sys

DASH = "—"
MILESTONE_TITLE_PATTERN = f"M<nn> {DASH} <Description> (v<version>)"
# A hotfix milestone takes no `M<nn>`, so the plan's numbering skips it (#613).
HOTFIX_TITLE_PATTERN = f"Hotfix v<version> {DASH} <Summary>"

# Three parts, or four in a calendar-versioned project (`0.26.45.1`, #613).
_SEMVER = r"\d+\.\d+\.\d+(?:\.\d+)?(?:-[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?"
_PRE_RELEASE_VERSION = re.compile(rf"v?({_SEMVER})")
_TITLE = re.compile(rf"M(\d+) {DASH} (.*) \(v({_SEMVER})\)", re.DOTALL)
_HOTFIX_TITLE = re.compile(rf"Hotfix v({_SEMVER}) {DASH} (.*)", re.DOTALL)
_FORMS = f"`{MILESTONE_TITLE_PATTERN}` or, for a hotfix, `{HOTFIX_TITLE_PATTERN}`"


def _description_reason(description):
    """The reason a description is not one clean line, else None."""
    if not description.strip():
        return "the milestone description is empty"
    if "\n" in description or "\r" in description:
        return "the milestone description is not one line"
    if description != description.strip() or "  " in description:
        return f"the milestone description {description!r} has extra spaces"
    if description.endswith("."):
        return f"the milestone description {description!r} ends with a period"
    return None


def _parent_or_same(title_version, version):
    """True when a tag `version` may carry a title naming `title_version`: the same version, or
    for a patch release (no pre-release) an earlier patch of the same MAJOR.MINOR. A four-part
    version has no parent: each micro segment closes its own milestone (#613)."""
    if title_version == version:
        return True
    if "-" in version or "-" in title_version:
        return False
    tag, title = version.split("."), title_version.split(".")
    if len(tag) != 3 or len(title) != 3:
        return False
    return tag[:2] == title[:2] and int(title[2]) < int(tag[2])


def _hotfix_title_reason(version, match, milestone_title, message):
    """The reason a `Hotfix v<version> — <Summary>` message is not the tag message of
    `version`, else None: the title names the hotfix's own version only (#613)."""
    title_version, summary = match.groups()
    reason = _description_reason(summary)
    if reason:
        return reason
    if title_version != version:
        return f"tag message {message!r} names v{title_version}, not v{version}"
    if milestone_title is not None and message != milestone_title:
        return f"tag message {message!r} is not the milestone title {milestone_title!r}"
    return None


def _milestone_title_reason(version, message, milestone_title):
    wanted = _PRE_RELEASE_VERSION.fullmatch(version or "")
    if not wanted:
        return (f"version {version!r} is not MAJOR.MINOR.PATCH, MAJOR.MINOR.PATCH.MICRO, or "
                "either with -<pre-release>")
    version = wanted.group(1)
    if "\n" in message or "\r" in message:
        return f"tag message {message!r} is not one line"
    hotfix = _HOTFIX_TITLE.fullmatch(message)
    if hotfix:
        return _hotfix_title_reason(version, hotfix, milestone_title, message)
    match = _TITLE.fullmatch(message)
    if not match:
        return f"tag message {message!r} does not read {_FORMS}"
    number, description, title_version = match.groups()
    if len(number) < 2:
        return f"milestone number M{number} is not zero-padded to two digits"
    reason = _description_reason(description)
    if reason:
        return reason
    if not _parent_or_same(title_version, version):
        return (f"tag message {message!r} names v{title_version}, not v{version} or the "
                "milestone a patch release of it takes its title from")
    if milestone_title is not None and message != milestone_title:
        return f"tag message {message!r} is not the milestone title {milestone_title!r}"
    return None


def check_message(version, message, milestone_title=None):
    """None when `message` is the release tag message for `version` (and, given, for the
    milestone `milestone_title`); otherwise the reason it is not."""
    return _milestone_title_reason(version, message, milestone_title)


def tag_subject(version):
    """The subject of the local annotated tag `v<version>`; ValueError when it is missing or
    lightweight."""
    tag = "v" + version.lstrip("v")
    result = subprocess.run(
        ["git", "for-each-ref", f"refs/tags/{tag}", "--format=%(objecttype)%00%(contents:subject)"],
        capture_output=True, text=True, check=False)
    if result.returncode != 0:
        raise ValueError(f"git for-each-ref failed: {result.stderr.strip()}")
    line = result.stdout.rstrip("\n")
    if not line:
        raise ValueError(f"no local tag {tag}")
    kind, _, subject = line.partition("\0")
    if kind != "tag":
        raise ValueError(f"{tag} is a lightweight tag; release tags are annotated")
    return subject


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=f"Check a release tag message: {MILESTONE_TITLE_PATTERN}, or "
                    f"{HOTFIX_TITLE_PATTERN}, the milestone title verbatim.")
    parser.add_argument("version", help="the release version, MAJOR.MINOR.PATCH[.MICRO]")
    parser.add_argument("message", nargs="?",
                        help="the tag message; default: the local annotated tag's subject")
    parser.add_argument("--milestone", help="the milestone title, M<nn> — <Description> (vX.Y.Z) "
                        "or Hotfix vX.Y.Z — <Summary>")
    args = parser.parse_args(argv)
    message = args.message
    if message is None:
        try:
            message = tag_subject(args.version)
        except ValueError as error:
            print(f"release_tag: {error}", file=sys.stderr)
            return 1
    reason = check_message(args.version, message, args.milestone)
    if reason:
        print(f"release_tag: {reason}; expected {_FORMS}", file=sys.stderr)
        return 1
    form = HOTFIX_TITLE_PATTERN if _HOTFIX_TITLE.fullmatch(message) else MILESTONE_TITLE_PATTERN
    print(f"release_tag: v{args.version.lstrip('v')} message matches `{form}`")
    return 0


if __name__ == "__main__":
    sys.exit(main())
