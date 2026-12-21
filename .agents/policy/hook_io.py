"""Helpers a runtime hook adapter shares (#1385): adapter_grok.py imports them from here, so
the rule each one holds has one home outside the adapter.
"""
import os
import sys
from pathlib import Path

try:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import policy  # noqa: E402
except BaseException:  # noqa: BLE001 - without the policy no temporary file is read
    policy = None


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
