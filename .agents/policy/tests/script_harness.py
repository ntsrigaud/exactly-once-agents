"""Shared fixtures for the script tests: run a script in this process, and quiet git.

Not a test module (no `test_` prefix): discovery imports it only through the tests using it.

`run_script` runs `python3 <script> <args>` inside the test process: the same `__main__` code,
the same arguments, environment, working directory, and standard input, with the exit status,
standard output, and standard error returned as a `subprocess.CompletedProcess`. A `gh` call the
script makes is served in process too when the `gh` found on the script's PATH is a Python fake.
Every other command (git above all) still runs as a real process. Starting an interpreter per
script run and per faked `gh` call cost about 20 ms each, which made up most of the suite's time
(ticket 9.6). Each test file keeps at least one test that runs its script as a real process.
"""
import contextlib
import io
import os
import runpy
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import warnings
from pathlib import Path
from unittest import mock

# Test repositories run no automatic maintenance. Since git 2.47, commit, merge, rebase,
# cherry-pick, and fetch start `git maintenance run --auto` detached by default; it can outlive the
# command and write into `.git` while the test removes the directory ("OSError: Directory not
# empty: '.git'"), and it costs one more process per command. GIT_CONFIG_COUNT needs git 2.31.
QUIET_GIT = {"GIT_CONFIG_COUNT": "2",
             "GIT_CONFIG_KEY_0": "maintenance.auto", "GIT_CONFIG_VALUE_0": "false",
             "GIT_CONFIG_KEY_1": "gc.auto", "GIT_CONFIG_VALUE_1": "0"}

# A push to a local path unsets GIT_CONFIG_COUNT before it starts `receive-pack`, which then runs
# `gc --auto` (git 2.47 and later: `git maintenance run --auto`) in the receiving repository with
# its own settings. Every bare repository a test pushes into carries these in its config.
QUIET_BARE_CONFIG = (("maintenance.auto", "false"), ("gc.auto", "0"),
                     ("receive.autoGc", "false"))

_REAL_RUN = subprocess.run

# The warning filters of `python3 <script>` without -W, PYTHONWARNINGS, or development mode.
INTERPRETER_WARNING_FILTERS = (("default", DeprecationWarning, "__main__"),
                               ("ignore", DeprecationWarning, ""),
                               ("ignore", PendingDeprecationWarning, ""),
                               ("ignore", ImportWarning, ""),
                               ("ignore", ResourceWarning, ""))


def bare_push_target(path, *, env, branch=None):
    """`git init --bare [-b branch] path`, with automatic maintenance off in its own config.

    Use it for every bare repository a test pushes into (see QUIET_BARE_CONFIG).
    """
    path = Path(path)
    initial = ["-b", branch] if branch else []
    _REAL_RUN(["git", "init", "-q", "--bare", *initial, str(path)], env=env, check=True,
              capture_output=True, timeout=30)
    for key, value in QUIET_BARE_CONFIG:
        _REAL_RUN(["git", "config", "--file", str(path / "config"), key, value], env=env,
                  check=True, capture_output=True, timeout=30)
    return path


def _ignore_git_lock_files(directory, names):
    """`shutil.copytree` ignore callback: the `*.lock` files under `.git/` or a `*.git/` directory."""
    if not any(part.endswith(".git") for part in Path(directory).parts):
        return set()
    return {name for name in names if name.endswith(".lock")}


def copy_of_fixture(test, build):
    """A new temporary directory for `test` holding a copy of what `build(directory)` made.

    `build` runs once per test class, on the first test that asks; every test gets its own
    copy, so tests stay independent. Absolute paths inside the copy (a clone's remote URL) still
    name the original: the caller re-points them. Lock files (`*.lock`) inside a git directory
    (`.git/` or a bare `*.git/`) are not copied: one left by a git process can vanish during
    the copy. Other lock files in the fixture, such as `Cargo.lock`, are copied.
    """
    cls = type(test)
    if "_fixture_directory" not in cls.__dict__:
        directory = Path(tempfile.mkdtemp()).resolve()
        cls.addClassCleanup(shutil.rmtree, directory)
        build(directory)
        cls._fixture_directory = directory
    copy = Path(tempfile.mkdtemp()).resolve()
    test.addCleanup(shutil.rmtree, copy)
    shutil.copytree(cls._fixture_directory, copy, symlinks=True, dirs_exist_ok=True,
                    ignore=_ignore_git_lock_files)
    return copy


DEFAULT_TIMEOUT = 60  # seconds, as the subprocess calls this harness replaced had

# A timeout needs SIGALRM (Linux and macOS; not Windows) and the main thread, where unittest
# runs tests: Python cannot interrupt another thread. Elsewhere `run_script` has no timeout.
TIMEOUT_AVAILABLE = hasattr(signal, "SIGALRM") and hasattr(signal, "setitimer")

_timer_running = False  # a nested run_script (a faked gh) is covered by the outer timeout


class ScriptTimeout(AssertionError):
    """A script run in process did not finish within its timeout: the test fails."""


class _Alarm(BaseException):
    """Raised in the script by the timer; a BaseException, so its `except Exception` misses it."""


def _on_alarm(signum, frame):
    raise _Alarm


def run_script(script, args=(), *, env=None, cwd=None, input=None, errors="strict",
               timeout=DEFAULT_TIMEOUT):
    """`subprocess.run([sys.executable, script, *args], capture_output=True, text=True)`.

    In process; `errors` is how the captured output is decoded, as `subprocess.run` takes it.
    A script still running after `timeout` seconds (None: no limit) fails the test with
    `ScriptTimeout` naming it, after the state is restored. Without SIGALRM, or off the main
    thread, there is no timeout.
    """
    global _timer_running
    arm = (timeout is not None and TIMEOUT_AVAILABLE and not _timer_running
           and threading.current_thread() is threading.main_thread())
    if not arm:
        return _run_script(script, args, env, cwd, input, errors, False)
    previous = signal.signal(signal.SIGALRM, _on_alarm)
    _timer_running = True
    started = time.monotonic()
    earlier = signal.setitimer(signal.ITIMER_REAL, timeout)  # (delay, interval) set before
    try:
        return _run_script(script, args, env, cwd, input, errors, True)
    except _Alarm:
        raise ScriptTimeout(f"{Path(script).name} did not finish within {timeout} s") from None
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)  # also when _run_script failed early
        signal.signal(signal.SIGALRM, previous)
        _timer_running = False
        delay, interval = earlier
        if delay > 0:  # a timer set before the run: re-armed with what is left, or due now
            left = delay - (time.monotonic() - started)
            signal.setitimer(signal.ITIMER_REAL, max(left, 1e-6), interval)


def _run_script(script, args, env, cwd, input, errors, disarm):
    script = Path(script)
    env = dict(os.environ if env is None else env)
    saved_environ, saved_cwd = dict(os.environ), os.getcwd()
    saved_path, saved_argv, saved_stdin = list(sys.path), sys.argv, sys.stdin
    saved_modules = set(sys.modules)
    argv = [str(script), *map(str, args)]
    out, err = _stream("strict"), _stream("backslashreplace")
    try:
        os.environ.clear()
        os.environ.update(env)
        if cwd is not None:
            os.chdir(cwd)
        sys.argv = argv
        sys.path.insert(0, str(script.resolve().parent))
        sys.stdin = io.StringIO(input or "")
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
                mock.patch.object(subprocess, "run", _run), warnings.catch_warnings():
            # A new interpreter's default filters, not the test runner's: an unclosed file in
            # a fake must not write a ResourceWarning into the script's stderr.
            warnings.resetwarnings()
            for action, category, module in INTERPRETER_WARNING_FILTERS:
                warnings.filterwarnings(action, category=category, module=module, append=True)
            status = _execute(script)
    finally:
        if disarm:  # the outermost run only: a nested one stays under the outer timeout
            signal.setitimer(signal.ITIMER_REAL, 0)  # an alarm cannot cut the restore short
        os.environ.clear()
        os.environ.update(saved_environ)
        os.chdir(saved_cwd)
        sys.path[:], sys.argv, sys.stdin = saved_path, saved_argv, saved_stdin
        # A script's own modules (its `lib/` package) are loaded afresh on every run, as a new
        # interpreter would, so scripts copied to different directories never share them.
        root = os.path.join(script.resolve().parent, "")
        for name in set(sys.modules) - saved_modules:
            if str(getattr(sys.modules[name], "__file__", None) or "").startswith(root):
                del sys.modules[name]
    stdout, stderr = (_decode(stream, errors) for stream in (out, err))
    return subprocess.CompletedProcess(argv, status, stdout, stderr)


def _stream(errors):
    """A UTF-8 text stream over bytes, as a child's piped stdout (strict) or stderr."""
    return io.TextIOWrapper(io.BytesIO(), encoding="utf-8", errors=errors, write_through=True)


def _decode(stream, errors):
    """What `text=True` reads from the pipe: decoded with `errors`, universal newlines."""
    stream.flush()
    text = stream.buffer.getvalue().decode("utf-8", errors)
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _execute(script):
    """Run the script as `__main__`; return the exit status the interpreter would."""
    try:
        runpy.run_path(str(script), run_name="__main__")
    except SystemExit as exit:
        if exit.code is None:
            return 0
        if isinstance(exit.code, int):
            return exit.code
        print(exit.code, file=sys.stderr)
        return 1
    except Exception:  # noqa: BLE001 - an uncaught exception: traceback and status 1
        traceback.print_exc()
        return 1
    return 0


def _python_fake(command, env):
    """The path of the Python `gh` fake that `command` would run, or None."""
    if not isinstance(command, (list, tuple)) or not command or command[0] != "gh":
        return None
    found = shutil.which("gh", path=env.get("PATH"))
    if found is None:
        return None
    with open(found, "rb") as handle:
        first = handle.readline()
    return Path(found) if first.startswith(b"#!") and b"python" in first else None


def _run(command, *args, **kwargs):
    """subprocess.run, with a Python `gh` fake served in process."""
    env = kwargs.get("env")
    env = dict(os.environ if env is None else env)
    fake = _python_fake(command, env)
    supported = {"capture_output", "text", "check", "input", "env", "cwd", "timeout",
                 "errors", "encoding", "stdin", "stdout", "stderr", "universal_newlines"}
    # Anything this emulation does not cover runs as a real process.
    if (fake is None or args or set(kwargs) - supported
            or kwargs.get("stdin") not in (None, subprocess.DEVNULL)
            or any(kwargs.get(stream) not in (None, subprocess.PIPE)
                   for stream in ("stdout", "stderr"))):
        return _REAL_RUN(command, *args, **kwargs)
    text = bool(kwargs.get("text") or kwargs.get("universal_newlines")
                or kwargs.get("encoding") or kwargs.get("errors"))
    stdin = kwargs.get("input")
    if isinstance(stdin, bytes):
        stdin = stdin.decode()
    result = run_script(fake, command[1:], env=env, cwd=kwargs.get("cwd"), input=stdin,
                        errors=kwargs.get("errors") or "strict")
    captured = kwargs.get("capture_output")
    stdout = result.stdout if captured or kwargs.get("stdout") == subprocess.PIPE else None
    stderr = result.stderr if captured or kwargs.get("stderr") == subprocess.PIPE else None
    if stdout is None:
        sys.stdout.write(result.stdout)
    if stderr is None:
        sys.stderr.write(result.stderr)
    if not text:
        stdout = None if stdout is None else stdout.encode()
        stderr = None if stderr is None else stderr.encode()
    completed = subprocess.CompletedProcess(list(command), result.returncode, stdout, stderr)
    if kwargs.get("check"):
        completed.check_returncode()
    return completed
