#!/usr/bin/env python3
"""Draft one triage proposal for an open issue, or list the issues still waiting for one (#589).

The `issue-triage` skill posts one `TRIAGE-PROPOSAL` comment per open issue: its category, its
duplicate candidates with a grade, the code path checked, and a proposed priority and size. This
helper only reads. It never posts, closes, labels, or plans; posting is the agent's own
`gh issue comment <n> --body-file <draft>` after it completes the draft.

- `triage_issue.py <issue>` reads the issue and every other issue of the repository (open and
  closed, up to --limit), grades each by word overlap of title and body, and prints a draft:
  the category (from the title's Conventional type or a label, else a field to fill), the
  candidates graded Confident duplicate / Possibly related / Weak resemblance (or No match), each
  title in a code span so that no `@` mention or `#<n>` reference in it notifies anyone, the
  paths the issue names that stay inside this checkout (none through `..`, an absolute path, or
  a symlink) and whether each exists, and `<fill: ...>` fields for the code path checked, the
  priority, and the size. A Confident duplicate presets the outcome `duplicate #<n>`: prefer no
  ticket over a guessed or duplicate ticket. The grades are a starting point from word overlap;
  the agent confirms each by reading the candidate.
- `triage_issue.py --pending` lists the open issues that have no `TRIAGE-PROPOSAL` comment yet,
  counting only a comment by the owner, a member, or a collaborator (`authorAssociation`
  OWNER, MEMBER, or COLLABORATOR; the same rule decides exit 3), and leaving out planned work
  (a body that starts with a `**Ticket branch**:` or `**Sprint branch**:` line).
- `triage_issue.py --check <draft>` checks a completed draft before it is posted: every field
  present, no `<fill: ...>` left, and one last line `TRIAGE-PROPOSAL: <outcome>`, the outcome
  one of `ticket`, `no-ticket`, `needs-info`, or `duplicate #<n>`. It makes no `gh` call.

The repository is `github_repo` in .agents/config.json, else the one `gh repo view` names.

Exit codes: 0 done; 1 a gh call failed, the issue is not open, or the draft fails the check;
2 usage error; 3 the issue already has a `TRIAGE-PROPOSAL` comment (its URL is printed: edit
that comment rather than post a second).

Usage: scripts/triage_issue.py [--limit N] (<issue> | --pending | --check <draft>)
"""
import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

CONFIG = Path(__file__).resolve().parents[1] / ".agents" / "config.json"
MARKER = "TRIAGE-PROPOSAL:"
FIELDS = ("Category", "Duplicate candidates", "Code path checked", "Proposed priority",
          "Proposed size")
OUTCOME = re.compile(r"^TRIAGE-PROPOSAL: (ticket|no-ticket|needs-info|duplicate #\d+)$")
PLACEHOLDER = "<fill:"
# Who may write the proposal: GitHub's `authorAssociation` of the comment, as `gh` returns it.
# The repository owner, a member of the owning organisation, or an invited collaborator.
AUTHORISED = frozenset(("OWNER", "MEMBER", "COLLABORATOR"))
# Grades by score (0.6 title overlap + 0.4 body overlap), highest first.
GRADES = ((0.6, "Confident duplicate"), (0.3, "Possibly related"), (0.15, "Weak resemblance"))
MAX_CANDIDATES = 5
CONVENTIONAL = re.compile(r"^(\w+)(?:\([^)]*\))?!?:\s*")
TYPE_CATEGORY = {"fix": "bug", "feat": "feature", "docs": "docs", "perf": "bug"}
LABEL_CATEGORY = {"bug": "bug", "fix": "bug", "enhancement": "feature", "feat": "feature",
                  "feature": "feature", "documentation": "docs", "docs": "docs",
                  "question": "question"}
PLANNED = re.compile(r"^\*\*(Ticket|Sprint) branch\*\*:")
# A file path: directories, then a name whose extension starts with a letter, so a branch name
# such as `test/ticket-38.4` is not read as one.
PATH = re.compile(r"(?<![\w/.-])((?:[\w.-]+/)+[\w.-]*\.[A-Za-z]\w*)(?![\w.-])")
STOPWORDS = frozenset("""the and for with that this from when what which into then than are was
were has have had not but its can does did use used using also see via one two all any our
their there here they them should would could will just only more most some such each other
""".split())


def die(message, code=1):
    print(message, file=sys.stderr)
    sys.exit(code)


def gh(*args):
    result = subprocess.run(["gh", *args], capture_output=True, text=True, check=False)
    if result.returncode != 0:
        die(f"gh {' '.join(args[:2])} failed: {result.stderr.strip()}")
    return result.stdout


def repository():
    """`github_repo` from the config when it is set, else the checkout's GitHub repository."""
    try:
        configured = json.loads(CONFIG.read_text()).get("github_repo") or ""
    except (OSError, ValueError):
        configured = ""
    if configured and "{{" not in configured:
        return configured
    return gh("repo", "view", "--json", "nameWithOwner", "--jq", ".nameWithOwner").strip()


def words(text):
    """The content words of `text`: lower case, three letters or more, no stopword, a plural
    `s` dropped."""
    found = set()
    for word in re.findall(r"[a-z0-9_]+", (text or "").lower()):
        if len(word) < 3 or word in STOPWORDS:
            continue
        found.add(word[:-1] if len(word) > 4 and word.endswith("s") else word)
    return found


def overlap(a, b):
    return len(a & b) / len(a | b) if a and b else 0.0


def bare_title(title):
    return CONVENTIONAL.sub("", title or "", count=1)


def score(issue, other):
    title = overlap(words(bare_title(issue["title"])), words(bare_title(other["title"])))
    body = overlap(words(issue.get("body")), words(other.get("body")))
    return 0.6 * title + 0.4 * body


def grade(value):
    return next((name for floor, name in GRADES if value >= floor), None)


def proposal_comment(issue):
    """The URL of the issue's first comment with a `TRIAGE-PROPOSAL:` line written by an
    authorised author (AUTHORISED), or None. A marker from anyone else is untrusted text: it
    neither hides the issue from --pending nor blocks the draft."""
    for comment in issue.get("comments") or []:
        if comment.get("authorAssociation") not in AUTHORISED:
            continue
        if any(line.startswith(MARKER) for line in (comment.get("body") or "").splitlines()):
            return comment.get("url") or "(a comment without URL)"
    return None


def category(issue):
    match = CONVENTIONAL.match(issue.get("title") or "")
    if match and match.group(1).lower() in TYPE_CATEGORY:
        return TYPE_CATEGORY[match.group(1).lower()]
    for label in issue.get("labels") or []:
        name = (label.get("name") or "").lower()
        if name in LABEL_CATEGORY:
            return LABEL_CATEGORY[name]
    return f"{PLACEHOLDER} bug | feature | docs | question | support>"


def inside(root, path):
    """Whether `path` (relative, from untrusted text) stays under `root` once resolved.

    A path with a `..` segment or an absolute one is refused before any file system call; the
    rest is resolved, following symlinks, and must stay under the resolved `root`. A path the
    file system cannot resolve (too long, a symlink loop) is refused like an outside one. Python
    3.12 resolves a too-long name, and 3.13 a symlink loop, without an error, so the path is also
    stat'ed: only a missing file (or a parent that is not a directory) may fail that call."""
    parts = Path(path).parts
    if not parts or Path(path).is_absolute() or ".." in parts:
        return False
    try:
        base = root.resolve()
        if not (base / path).resolve().is_relative_to(base):
            return False
        try:
            (base / path).stat()
        except (FileNotFoundError, NotADirectoryError):
            pass
        return True
    except (OSError, RuntimeError, ValueError):
        return False


def code_span(text):
    """`text` (untrusted, one line) as a Markdown code span, so no `@login`, `@org/team`,
    `#<n>`, or URL in it mentions, notifies, or links anyone once the draft is posted. The
    fence is one backtick longer than the longest run of backticks in `text`."""
    text = " ".join((text or "").split()) or "(no title)"
    fence = "`" * (max((len(run) for run in re.findall(r"`+", text)), default=0) + 1)
    pad = " " if text.startswith("`") or text.endswith("`") else ""
    return f"{fence}{pad}{text}{pad}{fence}"


def named_paths(issue, root):
    """Each path the issue's body names that stays under `root`, with whether it is a file.

    The body is untrusted and the draft is posted publicly, so a path outside the checkout
    (`..`, absolute, or through a symlink) is left out: it is neither reported nor checked."""
    paths = dict.fromkeys(PATH.findall(issue.get("body") or ""))
    named = []
    for path in paths:
        if not inside(root, path):
            continue
        try:
            named.append((path, (root / path).is_file()))
        except (OSError, RuntimeError, ValueError):
            continue
    return named


def draft(issue, others, root):
    graded = []
    for other in others:
        if other["number"] == issue["number"]:
            continue
        name = grade(score(issue, other))
        if name:
            graded.append((score(issue, other), name, other))
    graded.sort(key=lambda item: (-item[0], -item[2]["number"]))
    graded = graded[:MAX_CANDIDATES]

    lines = [f"## Triage proposal for #{issue['number']}", "",
             f"- **Category**: {category(issue)}"]
    if graded:
        lines.append("- **Duplicate candidates**:")
        for value, name, other in graded:
            lines.append(f"  - {name}: #{other['number']} {code_span(other['title'])} "
                         f"({other['state'].lower()}), score {value:.2f}")
    else:
        lines.append("- **Duplicate candidates**: No match")
    paths = named_paths(issue, root)
    lines.append(f"- **Code path checked**: {PLACEHOLDER} the file and line you read to confirm "
                 "or refute the report>")
    for path, exists in paths:
        lines.append(f"  - `{path}` ({'exists' if exists else 'not in this checkout'})")
    duplicate = next((other for _, name, other in graded if name == GRADES[0][1]), None)
    if duplicate:
        lines += ["- **Proposed priority**: none (duplicate)",
                  "- **Proposed size**: none (duplicate)", "",
                  f"Proposal: no new ticket; #{issue['number']} duplicates "
                  f"#{duplicate['number']}.", "", f"{MARKER} duplicate #{duplicate['number']}"]
    else:
        lines += [f"- **Proposed priority**: {PLACEHOLDER} high | medium | low>",
                  f"- **Proposed size**: {PLACEHOLDER} phases, 1-5>", "",
                  f"Proposal: {PLACEHOLDER} one sentence; prefer no ticket over a guessed or "
                  "duplicate ticket>", "",
                  f"{MARKER} {PLACEHOLDER} ticket | no-ticket | needs-info | duplicate #<n>>"]
    return "\n".join(lines) + "\n"


def check(path):
    try:
        text = Path(path).read_text()
    except OSError as error:
        die(f"Cannot read {path}: {error}", 2)
    problems = []
    for field in FIELDS:
        # A value on the field's line, or an empty heading over nested `  - ` items, the form
        # draft() writes for its duplicate candidates.
        if not re.search(rf"^- \*\*{re.escape(field)}\*\*:(?: \S|[ \t]*\n  - \S)", text,
                         re.MULTILINE):
            problems.append(f"missing field: {field}")
    if PLACEHOLDER in text:
        problems.append(f"a {PLACEHOLDER} ...> field is still to fill")
    lines = text.rstrip().splitlines()
    markers = [line for line in lines if line.startswith(MARKER)]
    if len(markers) != 1 or not lines or lines[-1] != markers[0]:
        problems.append(f"the draft must end with exactly one {MARKER} line")
    elif not OUTCOME.match(markers[0]):
        problems.append(f"unknown outcome: {markers[0]!r} (ticket, no-ticket, needs-info, "
                        "duplicate #<n>)")
    if problems:
        print("\n".join(problems))
        return 1
    print(f"{path}: complete")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("issue", nargs="?", type=int, help="the issue number to draft for")
    parser.add_argument("--pending", action="store_true",
                        help="list open issues without a TRIAGE-PROPOSAL comment")
    parser.add_argument("--check", metavar="DRAFT", help="check a completed draft")
    parser.add_argument("--limit", type=int, default=500,
                        help="how many issues to read as candidates (default 500)")
    args = parser.parse_args(argv)
    if sum((args.issue is not None, args.pending, args.check is not None)) != 1:
        parser.error("give exactly one of <issue>, --pending, --check <draft>")
    if args.check is not None:
        return check(args.check)

    repo = repository()
    fields = "number,title,body,state,labels,comments,url"
    if args.pending:
        found = json.loads(gh("issue", "list", "--repo", repo, "--state", "open", "--limit",
                              str(args.limit), "--json", fields))
        for issue in sorted(found, key=lambda i: i["number"]):
            if PLANNED.match((issue.get("body") or "").lstrip()) or proposal_comment(issue):
                continue
            print(f"#{issue['number']} {issue['title']}")
        return 0

    issue = json.loads(gh("issue", "view", str(args.issue), "--repo", repo, "--json", fields))
    if (issue.get("state") or "").upper() != "OPEN":
        die(f"#{args.issue} is not open ({issue.get('state')}): nothing to triage")
    existing = proposal_comment(issue)
    if existing:
        die(f"#{args.issue} already has a triage proposal: {existing}\n"
            "Edit that comment rather than post a second.", 3)
    others = json.loads(gh("issue", "list", "--repo", repo, "--state", "all", "--limit",
                           str(args.limit), "--json", "number,title,body,state"))
    sys.stdout.write(draft(issue, others, Path.cwd()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
