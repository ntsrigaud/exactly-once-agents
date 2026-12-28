"""Helpers a runtime hook adapter shares (#1385): the adapters import them from here, so the
rule each one holds has one home outside the adapter.

integrity_denial is the check every PreToolUse adapter runs before each shell command
(template ADR 0070, decision 3; #1718): checks (a) and (b) of the integrity core,
integrity.check_git_directory, which list one directory and read one file per config file,
with no process and no network. The checkout checked is the one this file lies in
(ADAPTER_DIRECTORY), never the command's working directory, which the agent chooses: the
adapters run from the main checkout (Claude Code's `$CLAUDE_PROJECT_DIR`) or from a linked
worktree of it, and both share the common git directory a planted hook or program key would
run from. A copy outside any checkout has no git directory to check. Any error of the core,
or a core that cannot be imported, raises, and the adapter fails closed (template ADR 0013).
"""
import os
import sys
from pathlib import Path

try:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import policy  # noqa: E402
except BaseException:  # noqa: BLE001 - without the policy no temporary file is read
    policy = None

# A core that cannot be imported is kept as an error, raised once a check needs it.
INTEGRITY_ERROR = None
try:
    import integrity  # noqa: E402
except BaseException as exc:  # noqa: BLE001 - any import failure must fail closed
    integrity, INTEGRITY_ERROR = None, exc

# The directory whose checkout the check reads: this file's own.
ADAPTER_DIRECTORY = Path(__file__).resolve().parent

INTEGRITY_DENY = (
    "the shared git directory fails the integrity check run before each command "
    "(template ADR 0070, decision 3): {}. Every command of every session, the Lead's "
    "included, is refused until the maintainer inspects each file named and removes the "
    "hook or the key it names (a non-sample hook is deleted; a key is removed from the "
    "config file); no file exempts the check.")


def inside_checkout(start):
    """Whether `start` or a directory above it holds a `.git`, as integrity.git_dirs walks."""
    path = Path(start)
    return any(os.path.lexists(directory / ".git") for directory in (path, *path.parents))


def integrity_denial(start=None):
    """The deny reason while checks (a) or (b) fail for the checkout holding `start`
    (default ADAPTER_DIRECTORY), else None. Raises when the core cannot be imported or
    answers anything but a list of text findings: the adapter then fails closed."""
    start = Path(ADAPTER_DIRECTORY if start is None else start).resolve()
    if not inside_checkout(start):
        return None
    if integrity is None:
        raise RuntimeError(f"the integrity core could not be imported: {INTEGRITY_ERROR!r}")
    findings = integrity.check_git_directory(start)
    if not isinstance(findings, list) or not all(isinstance(item, str) for item in findings):
        raise TypeError(f"the integrity core answered {findings!r}, not a list of findings")
    return INTEGRITY_DENY.format("; ".join(findings)) if findings else None


def _resolved_under_temporary(path):
    """True when `path` resolves to a regular file below a temporary directory."""
    if policy is None:
        return False
    try:
        target = path.resolve()
    except OSError:
        return False
    if not target.is_file():
        return False
    normal = os.path.normpath(str(target))
    return any(normal.startswith(root) and normal != root.rstrip("/")
               for root in policy._TEMPORARY_DIRECTORIES)


def read_temporary_file(path):
    """The text of `path` when it is a literal absolute path under a temporary directory (same
    rules as policy._temporary_path) that still resolves to a regular file there, else None.

    A Reviewer's verdict file from `mktemp /tmp/review-<n>-XXXXXX` lies outside the worktree.
    The one home of this rule: adapter_grok.file_reader reads through it (#1121).
    """
    try:
        literal = Path(path)
        if not (literal.is_absolute() and policy is not None
                and policy._temporary_path(path, False, path)
                and _resolved_under_temporary(literal)):
            return None
        return literal.resolve().read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError, ValueError):
        return None
