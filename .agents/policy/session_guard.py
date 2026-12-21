"""Runtime-neutral core of the subagent process guard (#444, template ADR 0040).

A subagent ends with no running children: before it hands back, no process it started may
still run in its worktree. This module lists the processes whose working directory is inside
a checkout; each runtime adapter decides when to ask (the Claude Code adapter is
gate_on_stop.py, on SubagentStop). No hook I/O and no runtime payload formats.

It reads /proc (Linux). Without /proc (macOS) a process's parent comes from the system ps
through the shared reader, process_liveness.py (#1217), so ancestors works there too; but
neither ps flavour prints a working directory, so lingering_processes returns None (unknown,
never "no process") and the guard is skipped.
"""
import os
from pathlib import Path

PROC = Path("/proc")
COMMAND_LINE_CHARS = 200


def _parent(pid):
    """The parent pid from /proc/<pid>/stat, or without /proc from ps; None when it cannot be
    read. The reader is imported only without /proc, so a policy copy that lacks it still loads
    this module."""
    if not (PROC / "self").exists():
        import process_liveness
        line = process_liveness.ps(pid, "ppid")
        return int(line) if line and line.isdigit() else None
    try:
        stat = (PROC / str(pid) / "stat").read_text()
    except OSError:
        return None
    # The command name, in parentheses, may hold spaces or parentheses: split after the last.
    fields = stat[stat.rfind(")") + 2:].split()
    return int(fields[1]) if len(fields) > 1 else None


def ancestors(pid):
    """`pid` and every parent above it: the hook itself and the runtime that started it."""
    found = set()
    while pid and pid not in found:
        found.add(pid)
        pid = _parent(pid)
    return found


def _inside(path, root):
    return path == root or root in path.parents


def _command_line(pid):
    try:
        raw = (PROC / str(pid) / "cmdline").read_bytes()
    except OSError:
        return ""
    line = " ".join(part.decode(errors="replace") for part in raw.split(b"\0") if part)
    return line[:COMMAND_LINE_CHARS]


def lingering_processes(root, exclude=None):
    """[(pid, command line)] of the processes whose working directory is inside `root`.

    `exclude` holds pids never listed (default: this process and its ancestors). Returns None,
    unknown, when /proc is unavailable: ps prints no working directory. Processes of other
    users, and ones that exit while the list is read, are left out.
    """
    if not (PROC / "self" / "cwd").exists():
        return None
    root = Path(os.path.realpath(root))
    exclude = ancestors(os.getpid()) if exclude is None else set(exclude)
    found = []
    for entry in PROC.iterdir():
        if not entry.name.isdigit() or int(entry.name) in exclude:
            continue
        try:
            cwd = Path(os.readlink(entry / "cwd"))
        except OSError:
            continue
        if _inside(cwd, root):
            found.append((int(entry.name), _command_line(entry.name)))
    return sorted(found)
