#!/usr/bin/env python3
"""Say what changed in a pull request since the head a reviewer last judged.

Reads the PR's base branch and current head with `gh pr view <pr> --json baseRefName,headRefOid`,
fetches `origin/<base>`, and fetches the current head and the reviewed head (`--since`) only
when this clone lacks them. Then it prints one of three results on its first line:

- `identical`: the current head carries the same patch as the reviewed head against the PR's
  base (`scripts/lib/patch_identity.py`), as after a pure rebase. Nothing new to review.
- `delta`: the files the PR's own change gained or lost lines in since the reviewed head, with
  added and removed line counts per file and in total, and the command that shows the delta:
  `git diff <reviewed> <head>` when the base under the PR did not move, else
  `git range-diff <old merge base>..<reviewed> <new merge base>..<head>`. After a rebase, the
  counts compare the PR's own change against each head's merge base, line by line per file, so
  what the base gained is not counted.
- `rewrite`: the delta changes more than `REWRITE_SHARE` of the PR's changed lines (the larger
  of the reviewed and the current change): review the whole PR again. It lists the files too.

A binary file whose content differs counts as one changed line, in the delta and in the PR. A
file whose mode changed in the delta is listed with its old and new mode. Paths print as they
are, non-ASCII ones included (`core.quotePath=false`).

It only reads: `gh pr view`, and `git fetch`, `rev-parse`, `cat-file`, `merge-base`, `diff`,
and `patch-id` (the patch identity's own settings are those of `scripts/lib/patch_identity.py`).
It never switches branches, writes files, or posts anything, so it runs under the Reviewer's
read-only command policy (template ADR 0013).

It works on the repository of the current directory, not the one it was read from, so the
Reviewer runs the base branch's copy of this script and of `scripts/lib/` from a directory
outside the worktree: the PR under review never chooses how it is re-reviewed.

Exit codes: 0 a result was printed (identical, delta, or rewrite); 1 gh or git failed, or a
head is unknown; 2 usage error.

Usage: scripts/review_delta.py <pr> --since <reviewed-head>
"""
import argparse
import json
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lib import patch_identity  # noqa: E402

REMOTE = "origin"
# A delta that changes more than this share of the PR's changed lines is a rewrite.
REWRITE_SHARE = 0.5
COMMIT_ID = re.compile(r"[0-9a-fA-F]{4,64}")


class DeltaError(Exception):
    """gh or git failed, or a commit is unknown."""


def run(*command):
    try:
        return subprocess.run(command, capture_output=True, text=True, encoding="utf-8",
                              errors="replace", check=False)
    except OSError as error:
        raise DeltaError(f"`{command[0]}` could not run: {error}")


def git(*args):
    result = run("git", "-c", "core.quotePath=false", *args)
    if result.returncode != 0:
        raise DeltaError(f"`git {' '.join(args)}` failed: {result.stderr.strip()}")
    return result.stdout


def pr_view(pr):
    """The PR's (base branch, current head sha)."""
    result = run("gh", "pr", "view", pr, "--json", "baseRefName,headRefOid")
    if result.returncode != 0:
        raise DeltaError(f"`gh pr view {pr}` failed: {result.stderr.strip()}")
    try:
        data = json.loads(result.stdout)
        return data["baseRefName"], data["headRefOid"]
    except (ValueError, KeyError, TypeError):
        raise DeltaError(f"`gh pr view {pr}` returned no base and head")


def has_commit(rev):
    return run("git", "cat-file", "-e", f"{rev}^{{commit}}").returncode == 0


def commit(rev):
    """The full sha of `rev`, fetched from origin when this clone lacks it."""
    if not has_commit(rev):
        run("git", "fetch", "--quiet", REMOTE, rev)
    if not has_commit(rev):
        raise DeltaError(f"commit {rev[:12]} is not in this clone or on {REMOTE}")
    return git("rev-parse", "--verify", f"{rev}^{{commit}}").strip()


def numstat(*revs):
    """{path: (added, removed)} of `git diff --numstat <revs>`; a binary file is (1, 0)."""
    stats = {}
    for line in git("diff", "--no-color", "--no-renames", "--numstat", *revs, "--").splitlines():
        added, removed, path = line.split("\t", 2)
        stats[path] = (1, 0) if added == "-" else (int(added), int(removed))
    return stats


def changed_lines(base, head):
    """{path: (Counter of added lines, Counter of removed lines)} of the change base..head.

    A binary file counts as one added line naming its blob at `head` (or `deleted`), so two
    different contents differ by one line each way.
    """
    files, path, in_header = {}, None, False
    diff = git("diff", "--no-color", "--no-renames", "--unified=0", base, head, "--")
    for line in diff.splitlines():
        if line.startswith("diff --git "):
            path, in_header = None, True
        elif in_header and line.startswith(("--- ", "+++ ")):
            if line[4:] != "/dev/null":
                path = line[6:]
                files.setdefault(path, (Counter(), Counter()))
        elif line.startswith("@@"):
            in_header = False
        elif not in_header and path is not None and line[:1] in "+-":
            files[path][0 if line[0] == "+" else 1][line[1:]] += 1
    for path, (added, removed) in numstat(base, head).items():
        if (added, removed) == (1, 0) and path not in files:  # binary: no ---/+++ lines
            blob = run("git", "rev-parse", "--verify", "--quiet", f"{head}:{path}").stdout.strip()
            files[path] = (Counter({f"binary {blob or 'deleted'}": 1}), Counter())
    return files


def interdiff(old_base, old_head, new_base, new_head):
    """{path: (added, removed)}: how the PR's own change moved between two heads."""
    old, new = changed_lines(old_base, old_head), changed_lines(new_base, new_head)
    empty = (Counter(), Counter())
    stats = {}
    for path in sorted(set(old) | set(new)):
        (old_plus, old_minus), (new_plus, new_minus) = old.get(path, empty), new.get(path, empty)
        added = sum((new_plus - old_plus).values()) + sum((old_minus - new_minus).values())
        removed = sum((old_plus - new_plus).values()) + sum((new_minus - old_minus).values())
        if added or removed:
            stats[path] = (added, removed)
    return stats


def modes(base, head):
    """{path: (old mode, new mode)} of the files the change base..head touches."""
    entries = {}
    fields = git("diff", "--no-color", "--no-renames", "--raw", "-z", base, head, "--").split("\0")
    for meta, path in zip(fields[0::2], fields[1::2]):
        old_mode, new_mode = meta.lstrip(":").split(" ")[:2]
        entries[path] = (old_mode, new_mode)
    return entries


def mode_changes(old_base, old_head, new_base, new_head):
    """{path: (mode at the reviewed head, mode at the current head)} where they differ.

    A file that one change leaves alone keeps the mode the other change started from. An added
    or deleted file (mode 000000) is already counted by its lines.
    """
    old, new = modes(old_base, old_head), modes(new_base, new_head)
    changes = {}
    for path in sorted(set(old) | set(new)):
        before = old[path][1] if path in old else new[path][0]
        after = new[path][1] if path in new else old[path][0]
        if before != after and "000000" not in (before, after):
            changes[path] = (before, after)
    return changes


def size(stats):
    return sum(added + removed for added, removed in stats.values())


def classify(delta_lines, pr_lines):
    """`rewrite` when the delta changes more than REWRITE_SHARE of the PR, else `delta`."""
    return "rewrite" if delta_lines > REWRITE_SHARE * pr_lines else "delta"


def check_revisions(base, head, since):
    """Refuse values git would read as options, and heads that are not commit ids."""
    if not base or base.startswith("-"):
        raise DeltaError(f"`gh pr view` returned an invalid base branch {base!r}")
    for name, value in (("head", head), ("--since", since)):
        if not COMMIT_ID.fullmatch(value or ""):
            raise DeltaError(f"{name} {value!r} is not a commit id (4 to 64 hex digits)")


def report(pr, since):
    base, head = pr_view(pr)
    check_revisions(base, head, since)
    git("fetch", "--quiet", REMOTE, base)
    base_ref = f"{REMOTE}/{base}"
    head, since = commit(head), commit(since)
    if head == since or patch_identity.identical_patch(base_ref, since, head):
        return [f"identical: {head[:12]} carries the same patch as {since[:12]} against "
                f"{base_ref}; nothing new to review."]
    old_base = git("merge-base", base_ref, since).strip()
    new_base = git("merge-base", base_ref, head).strip()
    if old_base == new_base:
        stats = {path: lines for path, lines in numstat(since, head).items() if any(lines)}
        command = f"git diff {since} {head}"
    else:
        stats = interdiff(old_base, since, new_base, head)
        command = f"git range-diff {old_base}..{since} {new_base}..{head}"
    moved = mode_changes(old_base, since, new_base, head)
    pr_lines = max(size(numstat(old_base, since)), size(numstat(new_base, head)))
    delta_lines = size(stats)
    result = classify(delta_lines, pr_lines)
    added = sum(a for a, _ in stats.values())
    removed = sum(r for _, r in stats.values())
    changed = sorted(set(stats) | set(moved))
    files = f"{len(changed)} file" + ("" if len(changed) == 1 else "s")
    lines = [f"{result}: {files}, +{added} -{removed} since {since[:12]} "
             f"(the PR changes {pr_lines} lines; rewrite above {REWRITE_SHARE:.0%})"]
    for path in changed:
        parts = [path]
        if path in stats:
            parts.append("+{} -{}".format(*stats[path]))
        if path in moved:
            parts.append("mode {} -> {}".format(*moved[path]))
        lines.append("  " + " ".join(parts))
    if not changed:
        lines.append("  no changed lines: a mode, rename, or binary-only change")
    if result == "rewrite":
        lines.append("Review the whole PR again.")
    lines.append(f"Read the delta with: {command}")
    return lines


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Say what changed in a PR since its reviewed head: identical, delta, or "
                    "rewrite.")
    parser.add_argument("pr", help="the pull request number")
    parser.add_argument("--since", required=True, metavar="REVIEWED_HEAD",
                        help="the REVIEWED-HEAD of the previous verdict")
    args = parser.parse_args(argv)
    try:
        lines = report(args.pr, args.since)
    except DeltaError as error:
        print(f"review_delta: {error}", file=sys.stderr)
        return 1
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())
