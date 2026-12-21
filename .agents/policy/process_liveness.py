"""Whether a process runs, read with or without /proc (#1123, #1217).

Each answer is one of three values:

- running (RUNNING, True): the process runs, and is no zombie;
- not running (NOT_RUNNING, False): it has ended, is a zombie, or its pid now names another
  process than the start identity recorded for it;
- unknown (UNKNOWN, None): the host cannot tell, as when ps is not found, times out, cannot
  start, or exits with an error. A caller treats unknown as "cannot tell", never as "not
  running": it signals nothing and cleans nothing on a guess.

With /proc (Linux) the answer comes from /proc/<pid>/stat and ps never runs. Without /proc
(macOS) it comes from the system ps, run only from /bin or /usr/bin, never from PATH, in the C
locale and UTC, so a start time reads the same on every call. A pid ps does not list is
confirmed with os.kill(pid, 0) before it reads as not running, since a sandboxed or restricted
ps may skip, silent, a process it cannot see: gone is not running, a process the probe finds
(or may not signal) runs with no start identity to compare, and any other error is unknown.

Four users read processes through this module: the role launcher (scripts/agent_launch.py),
role binding (role_binding.py), the janitor (scripts/agents_clean.py) and the process guard
(session_guard.py). It is part of the runtime-neutral policy core: it imports nothing from scripts/, which
a project may lack.
"""
import os
import shutil
import subprocess
from pathlib import Path

PROC = Path("/proc")
PS_PATH = os.pathsep.join(("/bin", "/usr/bin"))
PS_ENV = {"LC_ALL": "C", "TZ": "UTC", "PATH": PS_PATH}
PS_TIMEOUT = 10

RUNNING = True
NOT_RUNNING = False
UNKNOWN = None
# The identity of a process that runs but that ps did not list: no state, no start identity.
_HIDDEN = ("", None)


def as_pid(value):
    """`value` when it is a positive integer pid, else None (files can hold anything)."""
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None


def has_proc(proc=PROC):
    """Whether this host has /proc (at `proc`) to read processes from (Linux); without it, ps."""
    return (proc / "self").exists()


def stat_fields(pid, proc=PROC):
    """The fields of <proc>/<pid>/stat after the command name, or None."""
    try:
        stat = (proc / str(pid) / "stat").read_text()
    except (OSError, TypeError):
        return None
    return stat[stat.rfind(")") + 2:].split()


def ps(pid, *keywords, wide=False):
    """The values ps prints for `pid` and `keywords`, as one line; "" when a ps that ran lists no
    such process (or `pid` is no pid); None when ps cannot tell (not found, timed out, unable to
    start, an error exit). Each keyword gets its own `-o` with an empty header, so neither
    procps nor BSD ps prints a header line; `-ww` keeps a long command line whole.

    Both ps flavours exit 1, silent, for a pid they do not list; an exit with a message on
    stderr, or any other code, is an error."""
    pid = as_pid(pid)
    if pid is None:
        return ""
    program = shutil.which("ps", path=PS_PATH)
    if program is None:
        return None
    command = [program, *(["-ww"] if wide else [])]
    for keyword in keywords:
        command += ["-o", f"{keyword}="]
    try:
        result = subprocess.run([*command, "-p", str(pid)], stdin=subprocess.DEVNULL,
                                capture_output=True, text=True, env=PS_ENV, timeout=PS_TIMEOUT)
    except (OSError, subprocess.SubprocessError):
        return None
    line = result.stdout.strip()
    if result.returncode == 0 and line:
        return line
    if result.returncode in (0, 1) and not line and not result.stderr.strip():
        return ""
    return None


def ps_fields(pid):
    """(state, process group, start time) of `pid` from ps; () when ps lists no such process;
    None when ps cannot tell or prints a line it cannot read. The start time is `lstart` (to the
    second, spaces collapsed); it stands last as it holds spaces."""
    line = ps(pid, "stat", "pgid", "lstart")
    if not line:
        return () if line == "" else None
    parts = line.split(None, 2)
    if len(parts) != 3 or not parts[1].isdigit():
        return None
    return parts[0], int(parts[1]), " ".join(parts[2].split())


def _identity(pid, proc):
    """(state, start identity) of `pid`; () when it does not run; None when unknown. The start
    identity is stat field 22 (clock ticks since boot) with /proc, `lstart` from ps without."""
    if as_pid(pid) is None:
        return ()
    if not has_proc(proc):
        found = ps_fields(pid)
        if found == ():
            return _probe(pid)
        return (found[0], found[2]) if found else found
    fields = stat_fields(pid, proc)
    if not fields or len(fields) <= 19:
        return ()
    return fields[0], fields[19]


def _probe(pid):
    """The identity of a `pid` ps did not list, from os.kill(pid, 0): () when it is gone,
    _HIDDEN when it runs (the probe succeeds, or may not signal it), None on any other error."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return ()
    except PermissionError:
        return _HIDDEN
    except (OSError, OverflowError):
        return None
    return _HIDDEN


def running(pid, proc=PROC):
    """RUNNING while `pid` runs and is no zombie, NOT_RUNNING when it does not, UNKNOWN when
    the host cannot tell."""
    return _answer(_identity(pid, proc))


def same_process(pid, start, proc=PROC):
    """RUNNING while `pid` is the same running process that was recorded with `start`, so a pid
    reused by a later process is NOT_RUNNING; UNKNOWN when the host cannot tell, as for a process
    that runs with no start identity to read."""
    found = _identity(pid, proc)
    answer = _answer(found)
    if answer is not RUNNING:
        return answer
    if found[1] is None:
        return UNKNOWN
    return RUNNING if start is not None and found[1] == str(start) else NOT_RUNNING


def _answer(found):
    if found is None:
        return UNKNOWN
    return RUNNING if found and not found[0].startswith("Z") else NOT_RUNNING
