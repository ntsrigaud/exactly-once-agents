"""Patch identity: do two heads of a pull request carry the same change? (template ADR 0014)

Two heads carry the same change when `git patch-id --verbatim` of each head's diff against its
merge base with the base branch is equal. `--verbatim` hashes every added, removed, and context
line with its whitespace; it ignores line numbers, hunk positions, and the order of files (what
a rebase changes). So a rebase onto a moved base that changes no line of the pull request's own
change keeps that patch id; a changed line, a whitespace-only change (indentation, a tab, a
trailing space), a changed binary file, a changed submodule pointer, an added, dropped, or
renamed file, or a conflict resolved differently changes it.

The diff must not depend on where the helper runs or how the repository is configured, so every
git command of the comparison:
- runs from the repository's top level, with `--no-replace-objects` (replace refs and grafts
  cannot stand one commit in for another) and without `GIT_DIFF_OPTS` or `GIT_EXTERNAL_DIFF`;
- forces each diff setting that configuration could change (DIFF_OPTIONS below): no color,
  external diff, or textconv driver (`diff.external`, `diff.<driver>.textconv`); a full-index
  binary diff, so a file the attributes mark binary is still named by its full blob id;
  `--no-relative` (`diff.relative`); `--ignore-submodules=none --submodule=short`
  (`diff.ignoreSubmodules`, `submodule.<name>.ignore`, `diff.submodule`), so a gitlink change
  is a hashed `Subproject commit` line; `a/` and `b/` prefixes (`diff.noprefix`,
  `diff.mnemonicPrefix`, `diff.srcPrefix`, `diff.dstPrefix`); `--no-renames` (`diff.renames`,
  `diff.renameLimit`); no order file (`diff.orderFile`); the myers algorithm with the indent
  heuristic (`diff.algorithm`, `diff.indentHeuristic`); three lines of context and no
  inter-hunk context (`diff.context`, `diff.interHunkContext`);
- sets `core.quotePath=true` and `diff.suppressBlankEmpty=false`, which have no option;
- reads the diff as bytes, so content in any encoding is hashed as it is.

The comparison fails closed: a git error (a bare repository with no top level, an unknown
commit, a git without one of these options), or an empty diff is never identical.
"""
import os
import subprocess

GIT_TIMEOUT = 60

# Global options for every git command of the comparison.
GIT_OPTIONS = ("--no-replace-objects", "-c", "core.quotePath=true",
               "-c", "diff.suppressBlankEmpty=false")

# Each one overrides a setting that would change which paths or lines the diff shows.
DIFF_OPTIONS = ("--no-color", "--no-ext-diff", "--no-textconv", "--binary", "--full-index",
                "--no-relative", "--ignore-submodules=none", "--submodule=short",
                "--src-prefix=a/", "--dst-prefix=b/", "--no-renames", "-O/dev/null",
                "--diff-algorithm=myers", "--indent-heuristic", "--unified=3",
                "--inter-hunk-context=0")

# Environment variables that change a diff behind the options above.
DIFF_ENVIRONMENT = ("GIT_DIFF_OPTS", "GIT_EXTERNAL_DIFF")


class GitError(Exception):
    """A git command failed; no patch identity can be claimed."""


def run_git(args, cwd=None, stdin=None, raw=False):
    """The output of `git <args>` (bytes when `raw`); a failure or a timeout raises GitError."""
    env = None
    if raw:
        env = {key: value for key, value in os.environ.items() if key not in DIFF_ENVIRONMENT}
    try:
        result = subprocess.run(["git", *args], cwd=cwd, input=stdin, capture_output=True,
                                text=not raw, check=False, timeout=GIT_TIMEOUT, env=env)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise GitError(f"git {' '.join(args[:2])}: {error}") from error
    if result.returncode != 0:
        stderr = result.stderr.decode(errors="replace") if raw else result.stderr
        raise GitError(f"git {' '.join(args[:2])}: {stderr.strip()}")
    return result.stdout


def top_level(cwd=None, git=run_git):
    """The repository's top-level directory; a bare repository or no repository raises."""
    top = git([*GIT_OPTIONS, "rev-parse", "--show-toplevel"], cwd=cwd, raw=True)
    top = os.fsdecode(top.rstrip(b"\n"))
    if not top:
        raise GitError("git rev-parse --show-toplevel: no working tree")
    return top


def patch_id(base, head, cwd=None, git=run_git):
    """The verbatim patch id of `head`'s change against its merge base with `base`, or None.

    None means there is no change to identify (an empty diff). Git errors raise GitError.
    """
    top = top_level(cwd, git)
    merge_base = git([*GIT_OPTIONS, "merge-base", base, head], cwd=top, raw=True)
    merge_base = merge_base.decode().strip()
    diff = git([*GIT_OPTIONS, "diff", *DIFF_OPTIONS, merge_base, head, "--"], cwd=top, raw=True)
    if not diff.strip():
        return None
    output = git([*GIT_OPTIONS, "patch-id", "--verbatim"], cwd=top, stdin=diff, raw=True)
    output = output.decode().split()
    return output[0] if output else None


def same_patch(earlier, current):
    """Pure comparison of two patch ids: equal and present."""
    return bool(earlier) and earlier == current


def identical_patch(base, earlier, current, cwd=None, git=run_git):
    """True only when `earlier` and `current` carry the same change against `base`."""
    try:
        return same_patch(patch_id(base, earlier, cwd, git), patch_id(base, current, cwd, git))
    except GitError:
        return False
