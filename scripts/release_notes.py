"""Print the GitHub Release notes or title of a release tag (#437, #457, #465, template ADR 0039).

The notes are the release's short summary, not its whole changelog section (#457): the
`### Highlights` block of the `## [<version>]` section of `CHANGELOG.md` at the tagged commit,
without its heading line, then one line linking the compare view from the previous release tag
and the full section:

    **Full Changelog**: <compare> · [CHANGELOG.md](<section>)

where `<compare>` is `https://github.com/<owner>/<repo>/compare/v<previous>...v<version>` and
`<section>` is `https://github.com/<owner>/<repo>/blob/<ref>/CHANGELOG.md#<anchor>`: `<ref>` is
`v<version>` by default, or the `--ref` given without its remote prefix (`main` for
`origin/main`), so notes built from another commit link the section as that commit has it
(template ADR 0042).

    python3 scripts/release_notes.py <version> [--ref <commit-ish>] [--repo <owner/name>]
        [--unreleased] [--config <path>]

`<version>` is `MAJOR.MINOR.PATCH`, or `MAJOR.MINOR.PATCH.MICRO` in a calendar-versioned project
(`0.26.45.1`, #613), with an optional `-<pre-release>`, with or without a leading `v`. `--ref` (default: the tag `v<version>`) is the commit whose `CHANGELOG.md` is read, through
`git show <ref>:CHANGELOG.md`; give `--ref HEAD` to read the notes before the tag exists. It
is a branch or tag name, `HEAD`, or a sha: a revision expression such as `HEAD~1`, or `@`,
cannot name the link and is refused with exit 2 (#512). The
section is the one whose heading is `## [<version>]`, with or without ` - YYYY-MM-DD` after it, up
to the next `## ` heading. Its first `### ` heading must be `### Highlights`; prose before it
(the intro of a section released before the block existed) is skipped, the block runs to the next
`### ` heading or the end of the section (template ADR 0042), and the anchor is GitHub's for the
section heading. `[Unreleased]` is refused as a version: a release's notes come from its own,
renamed section. Before the rename, `--unreleased` reads the block of the `## [Unreleased]`
section instead, as the Integrator does in the milestone-closing changelog PR; the CHANGELOG.md
link then has no anchor, since the heading's date is not known yet. A version whose local tag
`v<version>` exists is refused with `--unreleased`: its summary is in its own section.

The block is checked against three limits, `.agents/config.json` keys (`--config`, default: this
repository's config): `release_notes_max_bullets` (default 7) counts its list items, nested and
numbered ones included; `release_notes_max_line_length` (default 160) is the most characters on
one line; `release_notes_max_lines` (default 15) counts its non-blank lines. A missing file or key
takes the default, and `null` means no limit.

The previous release tag is the highest local `v<MAJOR.MINOR.PATCH>` tag below the version, by
number; a final release skips pre-release tags, so `v1.0.0` compares with `v0.9.0`, not
`v1.0.0-rc.2`. A four-part tag sorts after its three-part release: `v0.26.45.1` compares with
`v0.26.45`, and `v0.26.46` with `v0.26.45.1`. Fetch the tags first (`git fetch --tags`). Without a previous tag, the link lists
the tag's commits (`https://github.com/<owner>/<repo>/commits/v<version>`). `--repo` (default:
the GitHub repository of the `origin` remote) names the repository in the link.

With `--title`, the script prints the GitHub Release title instead (template ADR 0039):

    python3 scripts/release_notes.py <version> --title [--milestone "<title>" | --description
        "<text>"] [--repo <owner/name>] [--config <path>]

The title is `<Project> — <Description> (v<version>)`, an em dash (U+2014) with one space on each
side. `<Description>` comes from the subject of the local annotated tag `v<version>`, or from
`--milestone "<title>"`, read in either form: a milestone title, `M<nn> — <Description>
(vX.Y.Z)` or the older `M<nn> <Description> (vX.Y.Z)`, whose version is the release's or, for a
patch release, an earlier patch of the same MAJOR.MINOR (its parent milestone; a four-part
version has none); a hotfix milestone title, `Hotfix v<version> — <Summary>`, whose version is
the release's own and whose description is `Hotfix <Summary>` (#613); or a `release-dash` tag
subject, `Release v<version> — <Description>`. The leading `M<nn>` (or `Release v<version>`)
gives way to `<Project>`, and the version in the title is always the release's, named once. A source in neither form is refused with the reason; a tag made before the pattern
was strict (`Release v0.10.0 (formerly v3.3.0)`) takes `--description "<text>"` instead.
`<Project>` is `.agents/config.json → release_title_name` (`--config`, default: this
repository's config); when the file or the key is missing or null, it is the name of the GitHub
repository (`--repo`, else `origin`'s) with its first letter capitalised, and with neither the
script stops and asks for one of them.

The script only reads: it never creates a tag or a release. The maintainer writes the notes to a
file, prints the title, and passes both to `gh release create v<version> --verify-tag --title
"<title>" --notes-file <file>` (git-orchestration Section 10, Post-Merge Release Publishing).

Exit codes: 0 the notes or the title are printed on standard output; 1 the ref, `CHANGELOG.md`
at it, or the section is missing, or the section is empty, or its `### Highlights` block is
missing, not the section's first `###` heading, empty or over a limit, or, with `--title`, the
tag is missing or lightweight or the title source is in neither form (the reason is on standard
error); 2 usage
error: a version that is not one, `Unreleased`, no repository, a `release_title_name`, limit or
config that cannot be used, a title option without `--title`, `--ref` or `--unreleased` with it,
`--unreleased` with a version already tagged, or a `--ref` that is a revision expression.
"""
import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

CHANGELOG = "CHANGELOG.md"
DASH = "\u2014"
HIGHLIGHTS = "### Highlights"
# The summary limits (#457) and their defaults; a key set to null in the config is no limit.
DEFAULT_LIMITS = {"release_notes_max_bullets": 7, "release_notes_max_line_length": 160,
                  "release_notes_max_lines": 15}
DEFAULT_CONFIG = Path(__file__).resolve().parent.parent / ".agents" / "config.json"
TITLE_SOURCES = (f"a milestone title `M<nn> {DASH} <Description> (vX.Y.Z)` or `Hotfix vX.Y.Z "
                 f"{DASH} <Summary>`, or a tag subject `Release vX.Y.Z {DASH} <Description>`; pass "
                 "--description \"<text>\" for a tag made before the pattern was strict")
# Three parts, or four in a calendar-versioned project (`0.26.45.1`, #613), then a pre-release.
# Its groups: MAJOR, MINOR, PATCH, MICRO (None for three parts), and the pre-release.
_SEMVER = r"(\d+)\.(\d+)\.(\d+)(?:\.(\d+))?(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?"
_PARTS = ("major", "minor", "patch", "micro", "pre")
_PLAIN_SEMVER = (r"\d+\.\d+\.\d+(?:\.\d+)?(?:-[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?")
_VERSION = re.compile(rf"v?{_SEMVER}")
_TAG = re.compile(rf"v{_SEMVER}")
_SECTION = re.compile(r"## \[([^\]]+)\](?:\s.*)?")
_LINK_DEFINITION = re.compile(r"\[[^\]]+\]:\s+\S+.*")
_REPOSITORY = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
_REMOTE = re.compile(
    r"(?:https://|ssh://git@|git@)github\.com[/:]([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+?)(?:\.git)?/?")
_MILESTONE_TITLE = re.compile(rf"M\d+ (?:{DASH} )?(.+) \(v({_PLAIN_SEMVER})\)")
_HOTFIX_TITLE = re.compile(rf"Hotfix v({_PLAIN_SEMVER}) {DASH} (.+)")
_RELEASE_DASH = re.compile(rf"Release v({_PLAIN_SEMVER}) {DASH} (.+)")
_VERSION_IN_TEXT = re.compile(r"\bv?\d+\.\d+\.\d+\b")
_BULLET = re.compile(r"\s*(?:[-*+]|\d+[.)])\s")
_ANCHOR_DROPPED = re.compile(r"[^\w\- ]")
_GROUP = "### "


def parse_version(version):
    """`version` without its leading `v`; ValueError when it is not a release version."""
    match = _VERSION.fullmatch(version or "")
    if not match:
        raise ValueError(f"version {version!r} is not MAJOR.MINOR.PATCH, "
                         "MAJOR.MINOR.PATCH.MICRO, or either with -<pre-release>")
    return version.lstrip("v")


def _parts(pattern, version):
    """The named parts of `version`, matched in full by `pattern` (`_VERSION` or `_TAG`)."""
    return dict(zip(_PARTS, pattern.fullmatch(version).groups()))


def _precedence(version):
    """A sort key in SemVer precedence order for a parsed `version`; a four-part version
    `X.Y.Z.N` sorts after `X.Y.Z` and before the next patch and its pre-releases (#613)."""
    parts = _parts(_VERSION, version)
    numbers = (int(parts["major"]), int(parts["minor"]), int(parts["patch"]),
               -1 if parts["micro"] is None else int(parts["micro"]))
    if parts["pre"] is None:
        return numbers + (1, ())
    identifiers = tuple((0, int(part), "") if part.isdigit() else (1, 0, part)
                        for part in parts["pre"].split("."))
    return numbers + (0, identifiers)


def _section(text, label):
    """The heading line and the body lines of the `## [<label>]` section of a changelog `text`,
    the body without its trailing link reference definitions and blank lines at either end;
    ValueError when the section is missing or empty."""
    lines = text.splitlines()
    start = next((index for index, line in enumerate(lines)
                  if (match := _SECTION.fullmatch(line)) and match.group(1) == label), None)
    if start is None:
        raise ValueError(f"no `## [{label}]` section")
    end = next((index for index in range(start + 1, len(lines))
                if lines[index].startswith("## ")), len(lines))
    body = lines[start + 1:end]
    while body and (not body[-1].strip() or _LINK_DEFINITION.fullmatch(body[-1])):
        body.pop()
    while body and not body[0].strip():
        body.pop(0)
    if not body:
        raise ValueError(f"the `## [{label}]` section is empty")
    return lines[start], body


def changelog_section(text, version):
    """The body of the `## [<version>]` section of a changelog `text`, without its heading line,
    its trailing link reference definitions, and blank lines at either end; ValueError when the
    section is missing or empty."""
    return "\n".join(_section(text, version.lstrip("v"))[1])


def section_anchor(heading):
    """GitHub's anchor for a Markdown `heading` line: its text lower-cased, without the
    characters other than letters, digits, `_`, `-` and spaces, each space a `-`."""
    return _ANCHOR_DROPPED.sub("", heading.lstrip("#").strip().lower()).replace(" ", "-")


def highlights(body, label):
    """The `### Highlights` block of the body lines of the `## [<label>]` section, without its
    heading line and blank lines at either end; prose before it is skipped (template ADR 0042).
    ValueError when it is missing, not the section's first `###` heading, or empty."""
    first = next((index for index, line in enumerate(body) if line.startswith(_GROUP)), None)
    if first is None or body[first].rstrip() != HIGHLIGHTS:
        if any(line.rstrip() == HIGHLIGHTS for line in body):
            raise ValueError(f"the `{HIGHLIGHTS}` block is not the first `###` heading of the "
                             f"`## [{label}]` section")
        raise ValueError(f"the `## [{label}]` section has no `{HIGHLIGHTS}` block as its first "
                         "`###` heading; the Integrator writes the release summary there in the "
                         "milestone-closing changelog PR (template ADR 0039)")
    end = next((index for index in range(first + 1, len(body))
                if body[index].startswith(_GROUP)), len(body))
    block = body[first + 1:end]
    while block and not block[-1].strip():
        block.pop()
    while block and not block[0].strip():
        block.pop(0)
    if not block:
        raise ValueError(f"the `{HIGHLIGHTS}` block of the `## [{label}]` section is empty")
    return block


def check_highlights(block, label, limits):
    """ValueError with the reason when the `block` lines of the `## [<label>]` section are over
    one of the `limits` (a None limit is no limit)."""
    where = f"the `{HIGHLIGHTS}` block of the `## [{label}]` section"
    longest = limits.get("release_notes_max_line_length")
    if longest is not None:
        for number, line in enumerate(block, start=1):
            if len(line) > longest:
                raise ValueError(f"line {number} of {where} is {len(line)} characters, over "
                                 f"release_notes_max_line_length ({longest}): {line[:40]!r}...")
    bullets = sum(1 for line in block if _BULLET.match(line))
    most = limits.get("release_notes_max_bullets")
    if most is not None and bullets > most:
        raise ValueError(f"{where} has {bullets} bullets, over release_notes_max_bullets "
                         f"({most})")
    lines = sum(1 for line in block if line.strip())
    most = limits.get("release_notes_max_lines")
    if most is not None and lines > most:
        raise ValueError(f"{where} has {lines} lines, over release_notes_max_lines ({most})")


def previous_tag(version, tags):
    """The highest release tag in `tags` below `version`, skipping pre-release tags when
    `version` is a final release; None when there is none."""
    version = version.lstrip("v")
    key = _precedence(version)
    final = _parts(_VERSION, version)["pre"] is None
    candidates = [tag for tag in tags if _TAG.fullmatch(tag)
                  and _precedence(tag[1:]) < key
                  and not (final and _parts(_TAG, tag)["pre"] is not None)]
    return max(candidates, key=lambda tag: _precedence(tag[1:]), default=None)


def link_ref(ref, remotes):
    """`ref` as the link names it: without the `refs/remotes/` prefix and the name of one of the
    `remotes` (`origin/main` is `main`); any other ref unchanged. ValueError for a revision
    expression (`HEAD~1`, `main^`, `main@{1}`, `a..b`, `HEAD:path`, #512) or git's `@` for
    `HEAD`: GitHub's blob link takes a branch or tag name, `HEAD`, or a sha, never an expression."""
    if ref == "@" or re.search(r"[~^:?*\[\\\s]|\.\.|@\{", ref):
        raise ValueError(f"--ref {ref} is not a branch or tag name, HEAD, or a sha, so it cannot "
                         "name the CHANGELOG.md link; pass the branch or tag itself")
    if ref.startswith("refs/remotes/"):
        ref = ref[len("refs/remotes/"):]
    elif not any(ref.startswith(f"{remote}/") for remote in remotes):
        return ref
    return ref.split("/", 1)[1] if "/" in ref else ref


def release_notes(text, version, repository, previous, limits, unreleased=False, ref=None):
    """The notes: the `### Highlights` block of the section of `version` in `text` (of the
    `[Unreleased]` section when `unreleased`), checked against `limits`, then the line with the
    compare link from `previous` (or, when None, the link to the tag's commits) and the link to
    the section in `repository` at `ref` (default: the tag `v<version>`); ValueError with the
    reason when the block is missing, empty or over a limit."""
    version = version.lstrip("v")
    label = "Unreleased" if unreleased else version
    heading, body = _section(text, label)
    block = highlights(body, label)
    check_highlights(block, label, limits)
    base = f"https://github.com/{repository}"
    compare = (f"{base}/compare/{previous}...v{version}" if previous
               else f"{base}/commits/v{version}")
    section = f"{base}/blob/{ref or f'v{version}'}/{CHANGELOG}"
    if not unreleased:
        section += f"#{section_anchor(heading)}"
    summary = "\n".join(block)
    return f"{summary}\n\n**Full Changelog**: {compare} · [{CHANGELOG}]({section})\n"


def repository_from_url(url):
    """`owner/name` of a GitHub remote URL (HTTPS or SSH); None for any other URL."""
    match = _REMOTE.fullmatch(url.strip())
    return match.group(1) if match else None


def clean_description(text):
    """`text` when it is one clean line: not empty, no space at either end or doubled, no
    leading dash, no trailing period, no version; ValueError with the reason otherwise."""
    if not text.strip():
        raise ValueError("the description is empty")
    if "\n" in text or "\r" in text:
        raise ValueError(f"the description {text!r} is not one line")
    if text != text.strip() or "  " in text:
        raise ValueError(f"the description {text!r} has extra spaces")
    if text[0] in "-\u2013" + DASH:
        raise ValueError(f"the description {text!r} starts with a dash")
    if text.endswith("."):
        raise ValueError(f"the description {text!r} ends with a period")
    if _VERSION_IN_TEXT.search(text):
        raise ValueError(f"the description {text!r} names a version")
    return text


def _parent_or_same(named, version):
    """True when the version a milestone title `named` is the release `version` or, for a final
    patch release, an earlier final patch of the same MAJOR.MINOR (its parent milestone). A
    four-part version has no parent: each micro segment closes its own milestone (#613)."""
    if named == version:
        return True
    own, parent = _parts(_VERSION, version), _parts(_VERSION, named)
    return (all(v[key] is None for v in (own, parent) for key in ("pre", "micro"))
            and (own["major"], own["minor"]) == (parent["major"], parent["minor"])
            and int(parent["patch"]) < int(own["patch"]))


def title_description(source, version):
    """The description of a milestone title or a `release-dash` tag subject `source` for the
    release `version`; ValueError with the reason when `source` is in neither form, its
    description is not one clean line, or it names another version. A hotfix milestone,
    `Hotfix v<version> — <Summary>`, gives `Hotfix <Summary>`, so the Release title names the
    version once, in its parentheses (#613)."""
    version = version.lstrip("v")
    milestone = _MILESTONE_TITLE.fullmatch(source)
    hotfix = _HOTFIX_TITLE.fullmatch(source)
    tagged = _RELEASE_DASH.fullmatch(source)
    try:
        if hotfix:
            named, summary = hotfix.groups()
            if named != version:
                raise ValueError(f"the hotfix milestone title {source!r} names v{named}, not "
                                 f"v{version}")
            clean_description(summary)
            description = f"Hotfix {summary}"
        elif milestone:
            description, named = milestone.group(1), milestone.group(2)
            if not _parent_or_same(named, version):
                raise ValueError(f"the milestone title {source!r} names v{named}, not "
                                 f"v{version} or its parent milestone's version")
        elif tagged:
            named, description = tagged.groups()
            if named != version:
                raise ValueError(f"the tag subject {source!r} names v{named}, not v{version}")
        else:
            raise ValueError(f"{source!r} is in neither form")
        clean_description(description)
    except ValueError as error:
        raise ValueError(f"{error}; expected {TITLE_SOURCES}") from None
    return description


def release_title(name, description, version):
    """The GitHub Release title `<name> — <description> (v<version>)`."""
    return f"{name} {DASH} {description} (v{version.lstrip('v')})"


def default_title_name(repository):
    """The name of the GitHub `repository` (`owner/name`) with its first letter capitalised."""
    name = repository.split("/", 1)[1]
    return name[:1].upper() + name[1:]


def _config(path):
    """The config at `path` as a dict, empty when the file is missing; ValueError when it
    cannot be read or is not a JSON object."""
    try:
        with open(path, encoding="utf-8") as handle:
            config = json.load(handle)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as error:
        raise ValueError(f"cannot read the config {path}: {error}") from error
    if not isinstance(config, dict):
        raise ValueError(f"the config {path} is not a JSON object")
    return config


def configured_limits(path):
    """The summary limits of the config at `path`: each key of DEFAULT_LIMITS with its value,
    or its default when the file or the key is missing (null is no limit); ValueError when the
    config cannot be read or a value is not null or a positive whole number."""
    config = _config(path)
    limits = {}
    for key, default in DEFAULT_LIMITS.items():
        value = config.get(key, default)
        if value is not None and (isinstance(value, bool) or not isinstance(value, int)
                                  or value < 1):
            raise ValueError(f"{key} {value!r} in {path} is not null or a positive whole "
                             "number")
        limits[key] = value
    return limits


def configured_title_name(path):
    """`release_title_name` from the config at `path`, or None when the file or the key is
    missing or null; ValueError when the file cannot be read or the value is not one clean line
    without the long dash."""
    name = _config(path).get("release_title_name")
    if name is None:
        return None
    if (not isinstance(name, str) or not name.strip() or name != name.strip() or "  " in name
            or any(ch in name for ch in "\n\r" + DASH)):
        raise ValueError(f"release_title_name {name!r} in {path} is not a one-line name "
                         f"without extra spaces or {DASH}")
    return name


def tag_subject(version):
    """The subject of the local annotated tag `v<version>`; ValueError when it is missing or
    lightweight."""
    tag = f"v{version}"
    result = _git("for-each-ref", f"refs/tags/{tag}",
                  "--format=%(objecttype)%00%(contents:subject)")
    if result.returncode != 0:
        raise ValueError(f"git for-each-ref failed: {result.stderr.strip()}")
    line = result.stdout.rstrip("\n")
    if not line:
        raise ValueError(f"no local tag {tag}; fetch the tags (git fetch --tags), or pass "
                         "--milestone or --description")
    kind, _, subject = line.partition("\0")
    if kind != "tag":
        raise ValueError(f"{tag} is a lightweight tag; release tags are annotated")
    return subject


def _origin_repository():
    """`owner/name` of the `origin` remote, or None when it is missing or not on GitHub."""
    remote = _git("remote", "get-url", "origin")
    return repository_from_url(remote.stdout) if remote.returncode == 0 else None


def _print_title(args, version):
    """Print the Release title of `version` (template ADR 0039); the exit code."""
    try:
        name = configured_title_name(args.config or str(DEFAULT_CONFIG))
    except ValueError as error:
        print(f"release_notes: {error}", file=sys.stderr)
        return 2
    if name is None:
        repository = args.repo or _origin_repository()
        if repository is None:
            print("release_notes: release_title_name is not set and origin is not a GitHub "
                  "repository; set release_title_name in .agents/config.json, or pass --repo "
                  "<owner/name>", file=sys.stderr)
            return 2
        name = default_title_name(repository)
    try:
        if args.description is not None:
            description = clean_description(args.description)
        else:
            description = title_description(args.milestone or tag_subject(version), version)
    except ValueError as error:
        print(f"release_notes: {error}", file=sys.stderr)
        return 1
    print(release_title(name, description, version))
    return 0


def _git(*args):
    return subprocess.run(["git", *args], capture_output=True, text=True, check=False)


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Print the GitHub Release notes of v<version>: the ### Highlights block of "
                    "its CHANGELOG.md section at the tag, then the compare link to the previous "
                    "release tag and the link to the section.")
    parser.add_argument("version",
                        help="the release version, MAJOR.MINOR.PATCH[.MICRO][-<pre-release>]")
    parser.add_argument("--ref", help="the commit whose CHANGELOG.md is read and linked; default: "
                                       "v<version>")
    parser.add_argument("--repo", help="owner/name in the compare link; default: origin's")
    parser.add_argument("--title", action="store_true",
                        help="print the Release title, <Project> — <Description> (v<version>), "
                             "instead of the notes")
    parser.add_argument("--milestone", help="with --title: the milestone title to read the "
                                            "description from; default: the tag subject")
    parser.add_argument("--description",
                        help="with --title: the description, for a tag made before the pattern "
                             "was strict")
    parser.add_argument("--unreleased", action="store_true",
                        help="read the ### Highlights block of the [Unreleased] section, "
                             "before the release PR renames it")
    parser.add_argument("--config", help="the config that sets the release_notes_max_* limits "
                                         f"and release_title_name; default: {DEFAULT_CONFIG}")
    args = parser.parse_args(argv)
    if not args.title and (args.milestone is not None or args.description is not None):
        print("release_notes: --milestone and --description are used only with --title",
              file=sys.stderr)
        return 2
    if args.title and (args.ref is not None or args.unreleased
                       or (args.milestone is not None and args.description is not None)):
        print("release_notes: --title takes --milestone or --description, not both, and no "
              "--ref or --unreleased", file=sys.stderr)
        return 2
    if args.version.strip("[]").lower() == "unreleased":
        print("release_notes: [Unreleased] is not a release; rename it to `## [<version>] - "
              "YYYY-MM-DD` in the release PR and pass that version, or check its summary "
              "before the rename with <version> --ref <commit-ish> --unreleased",
              file=sys.stderr)
        return 2
    try:
        version = parse_version(args.version)
    except ValueError as error:
        print(f"release_notes: {error}", file=sys.stderr)
        return 2
    if args.repo is not None and not _REPOSITORY.fullmatch(args.repo):
        print(f"release_notes: --repo {args.repo!r} is not <owner/name>", file=sys.stderr)
        return 2
    if args.title:
        return _print_title(args, version)
    try:
        limits = configured_limits(args.config or str(DEFAULT_CONFIG))
    except ValueError as error:
        print(f"release_notes: {error}", file=sys.stderr)
        return 2
    repository = args.repo
    if repository is None:
        repository = _origin_repository()
        if repository is None:
            print("release_notes: origin is not a GitHub repository; pass --repo <owner/name>",
                  file=sys.stderr)
            return 2
    ref = args.ref or f"v{version}"
    if _git("rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}").returncode != 0:
        print(f"release_notes: no commit {ref}; tag v{version} first, or pass --ref",
              file=sys.stderr)
        return 1
    shown = _git("show", f"{ref}:{CHANGELOG}")
    if shown.returncode != 0:
        print(f"release_notes: no {CHANGELOG} at {ref}", file=sys.stderr)
        return 1
    tags = _git("tag", "-l", "v*")
    if tags.returncode != 0:
        print(f"release_notes: git tag failed: {tags.stderr.strip()}", file=sys.stderr)
        return 1
    if args.unreleased and f"v{version}" in tags.stdout.split():
        print(f"release_notes: v{version} is already tagged; --unreleased reads the summary of a "
              "release not tagged yet, so read the tagged release's own section without it",
              file=sys.stderr)
        return 2
    previous = previous_tag(version, tags.stdout.split())
    linked = None
    if args.ref is not None:
        remotes = _git("remote")
        if remotes.returncode != 0:
            print(f"release_notes: git remote failed: {remotes.stderr.strip()}", file=sys.stderr)
            return 1
        try:
            linked = link_ref(args.ref, remotes.stdout.split())
        except ValueError as error:
            print(f"release_notes: {error}", file=sys.stderr)
            return 2
    try:
        notes = release_notes(shown.stdout, version, repository, previous, limits,
                              unreleased=args.unreleased, ref=linked)
    except ValueError as error:
        print(f"release_notes: {error} in {CHANGELOG} at {ref}", file=sys.stderr)
        return 1
    sys.stdout.write(notes)
    return 0


if __name__ == "__main__":
    sys.exit(main())
