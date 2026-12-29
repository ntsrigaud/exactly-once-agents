#!/usr/bin/env python3
"""Check a pull request against its base: the merge, and named tests or a gate on the base.

The design is template ADR 0026. A Reviewer runs the base branch's copy of this file, never the
PR's: it writes `git show origin/<base>:scripts/review_base.py` into a directory from `mktemp -d` and runs
that copy from its worktree (`.claude/agents/reviewer.md`). The file is one standard-library
script that imports nothing from `scripts/`, so that one copy runs.

Usage:
  review_base.py <pr> --head <sha> [--test <id>]...
                 [--head-tests [--head-helpers] [--against <sha>]]
                 [--gate lint_command|test_command] [--timeout <seconds>]
  review_base.py --help

  <pr>       the pull request number (ASCII digits).
  --head     required: the 40-hex commit the Reviewer checked out and tested. It must equal
             the PR's head on GitHub and be present in this repository.
  --test     a unittest id (dotted Python name), up to 10 times; run on the base as
             `python3 -m unittest <ids>`, with the directory of each id's module
             (`tests` for `tests.test_x.C.m`) on PYTHONPATH, so a test file finds the helper
             modules beside it, as under `unittest discover -s tests`. When the id's
             top-level directory has no `__init__.py` (a namespace package), a regular
             package of that name elsewhere on the interpreter's path, such as a `tests`
             package a distribution installed into site-packages, shadows it and the id cannot
             import (#549); a failed run then names that package. Add the `__init__.py`, or
             use `--gate test_command`.
             A value with `/` or `:` is a test path instead, `<file>.py[:<name>]`, for a
             directory with no dotted name such as `.agents/policy/tests` (#1133):
             `.agents/policy/tests/test_policy.py:PolicyTest.test_x`. The file is a regular
             file of the checkout, named relative to its top level, where the helper runs:
             no absolute path, no `.`, `..`, or empty component, and no symlink on the way. It
             runs as `unittest discover -s <its directory>` imports it, as the module
             `<file stem>` with its directory on PYTHONPATH, so two test paths with one file
             name are refused.
  --head-tests  run the head's copy of each test path's file on the base, over the base's
             copy, so a test the PR adds shows whether it fails on the base. Every --test is
             then a test path, and the head's file must be a regular file.
  --head-helpers  with --head-tests, also write into the base worktree the head's copy of
             each module a head test file imports by bare name from its own directory
             (`import x`, `from x import y` for `<directory>/x.py`) that the base lacks, and
             of the modules those import in turn (#1667). It never replaces a file the base
             has, so a new test runs with the head's new helpers and the base's code, and
             shows which assertion fails without the change. The copies are listed on the
             `head helpers on base:` line.
  --against  with --head-tests, a full 40-hex commit id, an ancestor of the head and present
             in this repository, such as the head a fix round's previous verdict rejected
             (#1759): the worktree is that commit instead of the base, so the head's test
             files run on it, and each result line (`tests on <sha>:`, `head helpers on
             <sha>:`, `gate ... on <sha>:`, `result:`) names it in place of `base`. The merge
             is still checked against the base, and the configuration still comes from the
             base commit. A commit that is unknown or no ancestor of the head exits 3 before
             any worktree is added.
  --help, -h print this text and exit 0.

  review_test_command, a key of the base commit's `.agents/config.json` (never the head's, so a
             PR cannot choose the command it is checked with; #1847): a command template
             holding `{ids}`, for a project whose tests do not run on the host's python3,
             such as `make test TESTS="{ids}"` or a container's test command. --test and
             --head-tests then run it with `bash -c` in the base worktree, `{ids}` replaced by
             the --test values as given (dotted ids or test paths), each shell-quoted and
             separated by spaces, in place of `python3 -m unittest <ids>`; a
             `tests on base run with review_test_command:` line shows the command run.
             Default (the key absent): `python3 -m unittest <ids>`, as above. A value that
             is not a string or holds no `{ids}` exits 3 before any worktree is added.
  --gate     `lint_command` or `test_command`, read from the base commit's
             `.agents/config.json` (never the head's) and run on the base with `bash -c`.
  --timeout  the bound on the whole run, removal included: 30 to 570 seconds (default 300).

It reads the PR's base and head with `gh pr view <pr> --json baseRefName,headRefOid`, fetches
the base into its remote-tracking ref, and prints:
  - on the first line, the `review-base-*` worktrees left by earlier (or parallel) runs, which it
    never removes;
  - `merge: clean` or `merge: conflict` with the conflicting files
    (`git merge-tree --write-tree --name-only`), and whether the head contains the base;
  - with `--test` or `--gate`, the result of each on the base, run in a detached worktree at
    `<mkdtemp(prefix="review-base-")>/base` that it removes on every exit it can see. A test
    run that stops because a module cannot import prints
    `tests on base: MISSING MODULE <name> (<tests>)` in place of `FAILED` (#1667): no
    assertion ran. When the head adds that module beside a test file, a `note:` line after
    the output names its path and says to rerun with --head-tests --head-helpers. A test module
    that raises an ImportError while it loads (unittest's `Failed to import test module:`, or
    pytest's `ImportError while importing test module`), with the default command or a
    review_test_command, prints `tests on base: IMPORT ERROR <module> (<tests>)` in place of
    `FAILED`, with the ImportError's message: the module could not import and no assertion
    ran (#1847). A test that raises ImportError itself still prints `FAILED`.

It writes only that worktree (the head's test files with --head-tests, and the head's new
helpers with --head-helpers, among it, and its
`.git/worktrees/` entry), the base's remote-tracking ref,
and the unreferenced objects `git merge-tree --write-tree` stores. Every git call runs with
`core.hooksPath=/dev/null` and no pager. Checkout filters are not disabled (a residual risk, as
for the Reviewer's own checkout).

Exit codes:
  0  the head merges cleanly and every named test or gate passed on the base
  1  a conflict, or a test or gate that failed on the base or the --against commit (named), a
     missing module and a test module's ImportError included
  2  the time bound ran out (the unfinished step is named)
  3  invalid input, a failed gh or git call, an unreadable configuration value (a gate
     command, or a review_test_command that is not a string holding `{ids}`), an
     interrupting signal, or a worktree that could not be removed (its path is named)
"""
import ast
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time

REMOTE = "origin"
DEFAULT_TIMEOUT = 300
MIN_TIMEOUT = 30
# A shell call ends after 10 minutes; the bound stays under it, as in scripts/pr_wait.py.
MAX_TIMEOUT = 570
# Seconds of the bound kept for removing the worktree.
RESERVE = 20
# A gh or git read that runs longer than this has hung: an error, not the time bound.
READ_TIMEOUT = 60
MAX_TESTS = 10
GATES = ("lint_command", "test_command")
# The base's command for named tests (#1847): a template whose {ids} takes the test ids.
REVIEW_KEY = "review_test_command"
IDS = "{ids}"
PREFIX = "review-base-"
# The unset value `setup` leaves: exactly one `{{UPPER_SNAKE_NAME}}` token.
PLACEHOLDER = re.compile(r"\{\{[A-Z][A-Z0-9_]*\}\}", re.ASCII)
OUTPUT_TAIL = 40
SIGNALS = tuple(getattr(signal, name) for name in ("SIGTERM", "SIGINT", "SIGHUP")
                if hasattr(signal, name))

DIGITS = re.compile(r"[0-9]+", re.ASCII)
SHA = re.compile(r"[0-9a-f]{40}", re.ASCII)
TEST_ID = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*", re.ASCII)
# A test path (#1133): components of plain characters, the last a module file.
PATH_PART = re.compile(r"[A-Za-z0-9_.-]+", re.ASCII)
TEST_FILE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\.py", re.ASCII)
USAGE = ("usage: review_base.py <pr> --head <sha> [--test <id>|<file>.py[:<name>]]... "
         "[--head-tests [--head-helpers] [--against <sha>]] "
         "[--gate lint_command|test_command] "
         "[--timeout <seconds>]; --help for the details")
# The last line of a traceback for a module that cannot import (#1667).
MISSING_MODULE = re.compile(r"^ModuleNotFoundError: No module named '([A-Za-z0-9_.]+)'",
                            re.ASCII | re.MULTILINE)
# A test module that could not load (#1847): unittest's header for it, or pytest's.
LOAD_FAILED = re.compile(r"^(?:ImportError: Failed to import test module: (\S+)"
                         r"|ImportError while importing test module '([^']+)')", re.MULTILINE)
# The ImportError itself (not a ModuleNotFoundError, which MISSING_MODULE reads), with
# pytest's `E   ` prefix allowed.
IMPORT_ERROR = re.compile(r"^(?:E +)?ImportError: (?!Failed to import test module)(.+)$",
                          re.MULTILINE)


class UsageError(Exception):
    """The arguments fail their checks."""


class HelperError(Exception):
    """gh or git failed, a value from them is malformed, or the configuration is unreadable."""


class TimeBound(Exception):
    """The time bound ran out during the named step."""


class Interrupted(Exception):
    """A signal stopped the run."""


# --- arguments ---------------------------------------------------------------------------------

def test_path(value):
    """(file, name) of the test path `value`, `<file>.py[:<name>]` (`name` may be empty), or
    None for a dotted id (no `/` and no `:`); UsageError for a malformed path (#1133)."""
    if "/" not in value and ":" not in value:
        return None
    file, colon, name = value.partition(":")
    parts = file.split("/")
    if (colon and not TEST_ID.fullmatch(name)) or not TEST_FILE.fullmatch(parts[-1]) or any(
            part in (".", "..") or not PATH_PART.fullmatch(part) for part in parts):
        raise UsageError(f"--test {value!r} is neither a dotted Python name nor a relative "
                         f"<file>.py[:<name>] without '.', '..', or empty components")
    return file, name


def unittest_id(test):
    """The id unittest imports for `test`: a dotted id as given, a test path as
    `<file stem>[.<name>]`, the module its directory holds on PYTHONPATH."""
    path = test_path(test)
    if path is None:
        return test
    stem = os.path.basename(path[0])[:-len(".py")]
    return f"{stem}.{path[1]}" if path[1] else stem


def check_checkout_paths(tests, root):
    """UsageError unless each test path's file is a regular file under `root` (the checkout's
    top level, the working directory) reached through no symlink (#1133)."""
    real_root = os.path.realpath(root)
    for test in tests:
        path = test_path(test)
        if path is None:
            continue
        parts = path[0].split("/")
        for end in range(1, len(parts) + 1):
            if os.path.islink(os.path.join(root, *parts[:end])):
                raise UsageError(f"--test {test!r}: {'/'.join(parts[:end])} is a symlink")
        full = os.path.join(root, *parts)
        if not os.path.isfile(full) or not os.path.realpath(full).startswith(
                real_root + os.sep):
            raise UsageError(f"--test {test!r}: {path[0]} is not a file of this checkout")


def parse_args(argv):
    """(pr, head, tests, gate, timeout, head_tests, head_helpers, against) from `argv`, or
    UsageError."""
    pr, head, gate, timeout, tests, against = None, None, None, None, [], None
    head_tests = head_helpers = False
    seen = set()
    words = list(argv)
    index = 0
    while index < len(words):
        word = words[index]
        if word in ("--head-tests", "--head-helpers"):
            if word in seen:
                raise UsageError(f"{word} is given more than once")
            seen.add(word)
            head_tests = head_tests or word == "--head-tests"
            head_helpers = head_helpers or word == "--head-helpers"
            index += 1
        elif word in ("--head", "--test", "--gate", "--timeout", "--against"):
            if index + 1 >= len(words):
                raise UsageError(f"{word} needs a value")
            value = words[index + 1]
            index += 2
            if word != "--test":
                if word in seen:
                    raise UsageError(f"{word} is given more than once")
                seen.add(word)
            if word == "--head":
                if not SHA.fullmatch(value):
                    raise UsageError(f"--head {value!r} is not 40 lowercase hexadecimal digits")
                head = value
            elif word == "--against":
                if not SHA.fullmatch(value):
                    raise UsageError(f"--against {value!r} is not 40 lowercase hexadecimal "
                                     f"digits")
                against = value
            elif word == "--test":
                if test_path(value) is None and not TEST_ID.fullmatch(value):
                    raise UsageError(f"--test {value!r} is not a dotted Python name")
                tests.append(value)
                if len(tests) > MAX_TESTS:
                    raise UsageError(f"--test is given more than {MAX_TESTS} times")
            elif word == "--gate":
                if value not in GATES:
                    raise UsageError(f"--gate {value!r} is not one of {', '.join(GATES)}")
                gate = value
            else:
                if not DIGITS.fullmatch(value) or not (
                        MIN_TIMEOUT <= int(value) <= MAX_TIMEOUT):
                    raise UsageError(f"--timeout {value!r} is not {MIN_TIMEOUT} to "
                                     f"{MAX_TIMEOUT} seconds")
                timeout = int(value)
        elif pr is None and DIGITS.fullmatch(word):
            pr = word
            index += 1
        else:
            raise UsageError(f"unexpected argument {word!r}")
    if pr is None:
        raise UsageError("the pull request number is missing")
    if head is None:
        raise UsageError("--head is required")
    paths = [test for test in tests if test_path(test) is not None]
    if head_tests and (not tests or len(paths) < len(tests)):
        raise UsageError("--head-tests needs every --test to be a test path")
    if head_helpers and not head_tests:
        raise UsageError("--head-helpers needs --head-tests")
    if against is not None and not head_tests:
        raise UsageError("--against needs --head-tests")
    files = {}
    for test in paths:
        files.setdefault(unittest_id(test).split(".")[0], set()).add(test_path(test)[0])
    clash = next((module for module, names in files.items() if len(names) > 1), None)
    if clash is not None:
        raise UsageError(f"two --test paths name files that import as the module {clash}")
    return (pr, head, tests, gate, DEFAULT_TIMEOUT if timeout is None else timeout,
            head_tests, head_helpers, against)


# --- the run -----------------------------------------------------------------------------------

class Run:
    def __init__(self, timeout, clock):
        self.clock = clock
        self.deadline = clock() + timeout
        self.cleaning = False
        self.tmp = None
        self.path = None

    def left(self, step):
        """Seconds a step may take: what is left of the bound minus RESERVE."""
        seconds = self.deadline - RESERVE - self.clock()
        if seconds <= 0:
            raise TimeBound(step)
        return seconds

    def on_signal(self, signum, frame):
        # During removal a signal is ignored, so the removal finishes.
        if not self.cleaning:
            raise Interrupted(signal.Signals(signum).name)

    def call(self, program, args, step, *, read=True, ok=(0,)):
        """Run `program args` (no shell) and return the CompletedProcess. A read is bounded by
        READ_TIMEOUT (a hang is an error) and every call by what is left of the bound."""
        left = self.left(step)
        limit = min(left, READ_TIMEOUT) if read else left
        command = [program, *args]
        if program == "git":
            command = ["git", "-c", "core.hooksPath=/dev/null", "--no-pager", *args]
        env = dict(os.environ, GIT_TERMINAL_PROMPT="0")
        try:
            result = subprocess.run(command, capture_output=True, text=True, encoding="utf-8",
                                    errors="replace", stdin=subprocess.DEVNULL, env=env,
                                    timeout=limit, check=False)
        except subprocess.TimeoutExpired:
            if limit < left:
                raise HelperError(f"`{program} {' '.join(args[:2])}` hung for "
                                  f"{READ_TIMEOUT} s ({step})") from None
            raise TimeBound(step) from None
        except OSError as error:
            raise HelperError(f"`{program}` could not run: {error}") from None
        if result.returncode not in ok:
            raise HelperError(f"`{program} {' '.join(args[:3])}` failed ({step}): "
                              f"{result.stderr.strip()}")
        return result

    def git(self, *args, step, read=True, ok=(0,)):
        return self.call("git", list(args), step, read=read, ok=ok)


def worktree_paths(run, step):
    """Every worktree path of this repository, as `git worktree list` names it."""
    out = run.git("worktree", "list", "--porcelain", "-z", step=step).stdout
    return [field[len("worktree "):] for field in out.split("\0")
            if field.startswith("worktree ")]


def leftovers(paths):
    return [path for path in paths if os.path.basename(path) == "base"
            and os.path.basename(os.path.dirname(path)).startswith(PREFIX)]


def pr_view(run, pr):
    """The PR's (base branch, head sha) from gh, each checked before use."""
    out = run.call("gh", ["pr", "view", pr, "--json", "baseRefName,headRefOid"],
                   "reading the PR").stdout
    try:
        data = json.loads(out)
    except ValueError:
        raise HelperError(f"`gh pr view {pr}` printed no JSON") from None
    if not isinstance(data, dict):
        raise HelperError(f"`gh pr view {pr}` printed no object")
    base, head = data.get("baseRefName"), data.get("headRefOid")
    if not isinstance(head, str) or not SHA.fullmatch(head):
        raise HelperError(f"the PR's head {head!r} is not 40 hexadecimal digits")
    if not isinstance(base, str) or not base or base.startswith("-"):
        raise HelperError(f"the PR's base {base!r} is not a branch name")
    checked = run.git("check-ref-format", "--branch", base, step="checking the base name",
                      ok=(0, 1, 128))
    if checked.returncode != 0 or checked.stdout.strip() != base:
        raise HelperError(f"the PR's base {base!r} is not a branch name")
    return base, head


def base_config(run, base_sha):
    """The base commit's `.agents/config.json` as an object, or HelperError."""
    out = run.git("show", f"{base_sha}:.agents/config.json",
                  step="reading the base's configuration").stdout
    try:
        config = json.loads(out)
    except ValueError:
        raise HelperError("the base's .agents/config.json is not JSON") from None
    if not isinstance(config, dict):
        raise HelperError("the base's .agents/config.json is not a JSON object")
    return config


def base_config_value(run, base_sha, key):
    """`key` from the base commit's `.agents/config.json`, or HelperError."""
    value = base_config(run, base_sha).get(key)
    if not isinstance(value, str) or not value.strip() or PLACEHOLDER.fullmatch(value.strip()):
        raise HelperError(f"{key} in the base's .agents/config.json is empty, a placeholder, "
                          f"or not a string: {value!r}")
    return value


def review_test_command(run, base_sha):
    """The base commit's `review_test_command` template, or None when the key is absent: the
    tests then run as `python3 -m unittest <ids>` (#1847). HelperError for a value that is not
    a string holding `{ids}`. Never the head's value, so a PR cannot choose its own check."""
    config = base_config(run, base_sha)
    if REVIEW_KEY not in config:
        return None
    value = config[REVIEW_KEY]
    if not isinstance(value, str) or IDS not in value:
        raise HelperError(f"{REVIEW_KEY} in the base's .agents/config.json is not a string "
                          f"holding {IDS}: {value!r}")
    return value


def test_directories(root, tests):
    """The directories under `root` that hold the modules of the dotted `tests`, deepest first
    per id, each once: `tests.test_x.C.m` gives `<root>/tests`. A test file imports its helpers
    by bare name (`from install_support import ...`), as `unittest discover -s tests` allows,
    so the base run puts each such directory on PYTHONPATH (#512). A test path gives its file's
    directory, when it is one under `root` reached through no symlink (#1133)."""
    found = []
    for test in tests:
        path = test_path(test)
        if path is not None:
            directory = os.path.join(root, os.path.dirname(path[0]))
            if (os.path.isdir(directory) and os.path.realpath(directory)
                    == os.path.normpath(os.path.join(os.path.realpath(root),
                                                     os.path.dirname(path[0])))
                    and directory not in found):
                found.append(directory)
            continue
        parts = test.split(".")
        for end in range(len(parts) - 1, 0, -1):
            path = os.path.join(root, *parts[:end])
            if os.path.isdir(path) and not os.path.islink(path):
                if path not in found:
                    found.append(path)
                break
    return found


def run_in_group(run, command, cwd, output, step, path=(), limit=None):
    """Run `command` in its own process group from `cwd`, its output into the file `output`;
    return its exit status. At the bound the whole group is killed (TimeBound). `path` is put
    before PYTHONPATH. `limit` caps the step's seconds below what is left of the bound."""
    env = {name: value for name, value in os.environ.items()
           if name not in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_PREFIX")}
    if path:
        env["PYTHONPATH"] = os.pathsep.join([*path, *filter(None, [env.get("PYTHONPATH")])])
    left = run.left(step)
    if limit is not None:
        left = min(left, limit)
    with open(output, "w", encoding="utf-8") as sink:
        process = subprocess.Popen(command, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                                   stdout=sink, stderr=subprocess.STDOUT,
                                   start_new_session=True)
        try:
            return process.wait(timeout=left)
        except subprocess.TimeoutExpired:
            raise TimeBound(step) from None
        finally:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass  # the group has already exited
            process.wait()


# Run in the base worktree as the tests ran: where Python finds each top-level package named.
# find_spec of a top-level name locates it without importing it, so no project code runs.
SHADOW_PROBE = ("import importlib.util, sys\n"
                "for name in sys.argv[1:]:\n"
                "    spec = importlib.util.find_spec(name)\n"
                "    print(name, spec.origin if spec and spec.origin else '', sep='\\t')\n")


PROBE_BUDGET = 10  # seconds: the probe is diagnostic, so it never uses the rest of the bound


def shadowed_packages(run, tests, path):
    """After a failed `--test` run: each top-level package of `tests` that is a directory of the
    base worktree without `__init__.py` (a PEP 420 namespace package) but that Python resolves
    to a regular package elsewhere, such as a `tests` package a distribution installed into
    site-packages. A regular package anywhere on the import path wins over a namespace portion,
    whatever the order, so the dotted id cannot import while the project's own
    `unittest discover -s tests` still passes (#549). Return one note per such package, or the
    probe's failure."""
    names = []
    for test in tests:
        if test_path(test) is not None:
            continue  # its module is a file on PYTHONPATH, not a namespace directory
        name = test.split(".")[0]
        directory = os.path.join(run.path, name)
        if (name not in names and os.path.isdir(directory) and not os.path.islink(directory)
                and not os.path.exists(os.path.join(directory, "__init__.py"))):
            names.append(name)
    if not names:
        return []
    output = os.path.join(run.tmp, "probe.txt")
    try:
        code = run_in_group(run, [sys.executable, "-c", SHADOW_PROBE, *names], run.path, output,
                            "probing the test packages", path=path, limit=PROBE_BUDGET)
    except TimeBound:
        return ["the package probe was skipped: it ran out of time (it never changes the "
                "result of the test run)"]
    if code != 0:
        return [f"the package probe failed, exit {code}"]
    root = os.path.realpath(run.path)
    found = []
    for line in tail(output):
        name, _, origin = line.partition("\t")
        if name in names and origin and not os.path.realpath(origin).startswith(root + os.sep):
            found.append(f"`{name}` resolves to {origin}, a regular package outside the base "
                         f"worktree, which shadows the namespace directory {name}/ (it has no "
                         f"__init__.py; PEP 420, #549): a test id under {name}. cannot import "
                         f"with this interpreter. Add {name}/__init__.py in the project, or "
                         f"check the base with --gate test_command")
    return found


def tail(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            lines = handle.read().splitlines()
    except OSError:
        return []
    return lines[-OUTPUT_TAIL:]


def quiet_git(run, *args, limit):
    """A git call of the removal: in its own session, so a terminal's Ctrl-C does not stop it,
    and bounded by what is left of the whole run (at least one second)."""
    return subprocess.run(["git", "-c", "core.hooksPath=/dev/null", "--no-pager", *args],
                          capture_output=True, text=True, errors="replace",
                          stdin=subprocess.DEVNULL, start_new_session=True, check=False,
                          timeout=max(min(run.deadline - run.clock(), limit), 1))


def registered(run):
    """Whether this run's worktree is in `git worktree list` (True when that cannot be read:
    the removal is then tried, and names the path if it fails)."""
    try:
        out = quiet_git(run, "worktree", "list", "--porcelain", "-z", limit=READ_TIMEOUT)
    except (subprocess.TimeoutExpired, OSError):
        return True
    if out.returncode != 0:
        return True
    paths = {os.path.realpath(field[len("worktree "):]) for field in out.stdout.split("\0")
             if field.startswith("worktree ")}
    return os.path.realpath(run.path) in paths


def remove(run):
    """Remove this run's worktree, then its temporary directory; return what is left behind.
    Only the worktree this run added: never `git worktree prune`, never another worktree."""
    if run.path is not None and registered(run):
        try:
            result = quiet_git(run, "worktree", "remove", "--force", run.path,
                               limit=MAX_TIMEOUT)
            failure = result.stderr.strip() if result.returncode != 0 else None
        except (subprocess.TimeoutExpired, OSError) as error:
            failure = str(error)
        if failure is not None:
            print(f"Error: `git worktree remove --force {run.path}` failed: {failure}",
                  file=sys.stderr)
            return [run.path]
    if run.tmp is not None and os.path.lexists(run.tmp):
        try:
            shutil.rmtree(run.tmp)
        except OSError as error:
            print(f"Error: could not remove {run.tmp}: {error}", file=sys.stderr)
            return [run.tmp]
    run.path = run.tmp = None
    return []


def write_head_file(run, head, file, step, option):
    """Write the head's copy of `file` into the base worktree and return its text. No
    component of its path in the base worktree may be a symlink, so the write stays inside
    the worktree."""
    parts = file.split("/")
    for end in range(1, len(parts) + 1):
        if os.path.islink(os.path.join(run.path, *parts[:end])):
            raise HelperError(f"{option}: {'/'.join(parts[:end])} is a symlink in the base")
    content = run.git("cat-file", "blob", f"{head}:{file}", step=step).stdout
    target = os.path.join(run.path, *parts)
    os.makedirs(os.path.dirname(target), exist_ok=True)
    with open(target, "w", encoding="utf-8") as handle:
        handle.write(content)
    return content


def copy_head_tests(run, head, tests):
    """Write the head's copy of each test path's file into the base worktree (#1133); return
    {file: text}. The head's entry must be a regular file."""
    step = "copying the head's test files"
    written = {}
    for test in tests:
        file = test_path(test)[0]
        listed = run.git("ls-tree", "-z", head, "--", file, step=step).stdout
        mode, _, rest = listed.partition(" ")
        if mode not in ("100644", "100755") or not rest.startswith("blob "):
            raise HelperError(f"--head-tests: {file} is not a regular file in the head {head}")
        written[file] = write_head_file(run, head, file, step, "--head-tests")
    return written


def head_files(run, head, directory, step, cache):
    """The names of the regular files directly in `directory` (relative to the checkout's
    top level, '' for the top level itself) in the head's tree, read once per directory."""
    if directory not in cache:
        listed = run.git("ls-tree", "-z", head, "--", f"{directory}/" if directory else ".",
                         step=step).stdout
        names = set()
        for field in listed.split("\0"):
            meta, _, path = field.partition("\t")
            mode, _, kind = meta.partition(" ")
            if mode in ("100644", "100755") and kind.startswith("blob "):
                names.add(os.path.basename(path))
        cache[directory] = names
    return cache[directory]


IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*", re.ASCII)


def imported_names(source, file):
    """The top-level module names `source` imports absolutely (`import a.b` and
    `from a.b import c` give `a`), in the order ast.walk meets them, each once."""
    try:
        tree = ast.parse(source, filename=file)
    except SyntaxError as error:
        raise HelperError(f"--head-helpers: {file} in the head does not parse: {error}") from None
    names = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            found = [node.module]
        else:
            continue
        for name in found:
            top = name.split(".")[0]
            if top not in names and IDENTIFIER.fullmatch(top):
                names.append(top)
    return names


def copy_head_helpers(run, head, written):
    """With --head-helpers (#1667): write into the base worktree the head's copy of each module
    a head test file (`written`, {file: text}) imports by bare name from its own directory,
    `<directory>/<name>.py`, when the head has it as a regular file and the base has no such
    path; then do the same for each module so copied. Return the copied paths in order. A
    file the base has is never replaced, so the tests run against the base's code."""
    step = "copying the head's new helpers"
    queue, seen, copied, cache = list(written.items()), set(written), [], {}
    while queue:
        file, content = queue.pop(0)
        directory = os.path.dirname(file)
        for name in imported_names(content, file):
            helper = f"{directory}/{name}.py" if directory else f"{name}.py"
            if helper in seen:
                continue
            seen.add(helper)
            if (os.path.lexists(os.path.join(run.path, *helper.split("/")))
                    or f"{name}.py" not in head_files(run, head, directory, step, cache)):
                continue
            queue.append((helper, write_head_file(run, head, helper, step, "--head-helpers")))
            copied.append(helper)
    return copied


def missing_modules(output, tests):
    """The modules the test run's output reports as missing (`ModuleNotFoundError: No module
    named '<name>'`), in order, each once (#1667). A test's own module or package is left
    out: its failure to import is a missing or shadowed test (#549), not a missing helper."""
    try:
        with open(output, encoding="utf-8", errors="replace") as handle:
            text = handle.read()
    except OSError:
        return []
    ids = [unittest_id(test) for test in tests]
    names = []
    for name in MISSING_MODULE.findall(text):
        if name not in names and not any(
                test == name or test.startswith(name + ".") for test in ids):
            names.append(name)
    return names


def import_failure(output):
    """(modules, message) when the test run's output shows a test module that raised an
    ImportError while it loaded (#1847): the modules from unittest's `Failed to import test
    module:` header (or pytest's), each once, and the first ImportError's message. None when
    it shows none, such as a test that raised ImportError itself: that test ran."""
    try:
        with open(output, encoding="utf-8", errors="replace") as handle:
            text = handle.read()
    except OSError:
        return None
    modules = []
    for unittest_name, pytest_path in LOAD_FAILED.findall(text):
        name = unittest_name or pytest_path
        if name not in modules:
            modules.append(name)
    error = IMPORT_ERROR.search(text)
    if not modules or error is None:
        return None
    return modules, error.group(1).strip()


def added_helpers(run, head, tests, missing):
    """For each missing module, the `<directory>/<name>.py` the head adds beside a test file
    and the base lacks: the files --head-helpers would copy (#1667)."""
    step = "finding the head's new helpers"
    cache, found = {}, []
    directories = []
    for test in tests:
        directory = os.path.dirname(test_path(test)[0])
        if directory not in directories:
            directories.append(directory)
    for name in missing:
        top = name.split(".")[0]
        for directory in directories:
            helper = f"{directory}/{top}.py" if directory else f"{top}.py"
            if (helper not in found
                    and not os.path.lexists(os.path.join(run.path, *helper.split("/")))
                    and f"{top}.py" in head_files(run, head, directory, step, cache)):
                found.append(helper)
    return found


def check_against(run, head, against):
    """HelperError unless `against` is a commit of this repository that is an ancestor of the
    head (#1759): a fix round's rejected head, before any worktree is added."""
    known = run.git("cat-file", "-e", f"{against}^{{commit}}",
                    step="finding the --against commit", ok=(0, 1, 128))
    if known.returncode != 0:
        raise HelperError(f"--against {against} is not a commit of this repository: fetch it "
                          f"first")
    ancestor = run.git("merge-base", "--is-ancestor", against, head,
                       step="comparing the --against commit and the head", ok=(0, 1))
    if ancestor.returncode != 0:
        raise HelperError(f"--against {against} is not an ancestor of the head {head}")


def check(run, pr, head, tests, gate, head_tests=False, head_helpers=False, against=None):
    """Print the checks; return 0 or 1 (exit codes 2 and 3 are raised). With `against`, the
    tests and the gate run on that commit instead of the base, and their lines name it."""
    label = "base" if against is None else against
    where = "the base" if against is None else against
    if any(test_path(test) is not None for test in tests):
        top = run.git("rev-parse", "--show-toplevel", step="finding the checkout").stdout
        if os.path.realpath(top.strip()) != os.path.realpath(os.getcwd()):
            raise HelperError(f"a --test path names a file from the checkout's top level: "
                              f"run review_base.py from {top.strip()}")
    found = leftovers(worktree_paths(run, "listing worktrees"))
    if found:
        print(f"leftovers: {', '.join(found)} (review-base worktrees of an earlier or a "
              f"parallel run; not removed: the Lead removes them with "
              f"`git worktree remove --force <path>`)", flush=True)
    else:
        print("leftovers: none", flush=True)

    base, gh_head = pr_view(run, pr)
    if gh_head != head:
        raise HelperError(f"--head {head} is not the PR's head on GitHub, {gh_head}: the PR "
                          f"moved after your checkout; check the new head")
    present = run.git("cat-file", "-e", f"{head}^{{commit}}", step="finding the head",
                      ok=(0, 1, 128))
    if present.returncode != 0:
        raise HelperError(f"--head {head} (the PR's head on GitHub: {gh_head}) is missing "
                          f"from this repository: fetch it first")
    if against is not None:
        check_against(run, head, against)
    tracking = f"refs/remotes/{REMOTE}/{base}"
    run.git("fetch", "--quiet", "--no-tags", "--no-prune", "--no-recurse-submodules",
            "--no-write-fetch-head", "--no-auto-maintenance", REMOTE,
            f"+refs/heads/{base}:{tracking}", step=f"fetching {base}", read=False)
    base_sha = run.git("rev-parse", "--verify", "--quiet", "--end-of-options",
                       f"{tracking}^{{commit}}", step="reading the base").stdout.strip()
    if not SHA.fullmatch(base_sha):
        raise HelperError(f"the base {base} resolved to {base_sha!r}")
    print(f"pr #{pr}: base {base} at {base_sha}, head {head}", flush=True)

    status = 0
    merged = run.git("merge-tree", "--write-tree", "--name-only", "--no-messages", "-z",
                     base_sha, head, step="merging", read=False, ok=(0, 1))
    fields = [field for field in merged.stdout.split("\0") if field]
    if not fields or not SHA.fullmatch(fields[0]):
        raise HelperError("`git merge-tree` printed no tree")
    if merged.returncode == 0:
        print("merge: clean", flush=True)
    else:
        status = 1
        print(f"merge: conflict in {len(fields) - 1} file(s):", flush=True)
        for path in fields[1:]:
            print(f"  {path}", flush=True)
    contains = run.git("merge-base", "--is-ancestor", base_sha, head,
                       step="comparing head and base", ok=(0, 1))
    print(f"head contains base: {'yes' if contains.returncode == 0 else 'no'}", flush=True)

    if not tests and gate is None:
        return status
    command = base_config_value(run, base_sha, gate) if gate is not None else None
    template = review_test_command(run, base_sha) if tests else None
    old_mask = signal.pthread_sigmask(signal.SIG_BLOCK, SIGNALS)
    try:
        run.tmp = tempfile.mkdtemp(prefix=PREFIX)
        run.path = os.path.join(run.tmp, "base")
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, old_mask)
    run.git("worktree", "add", "--quiet", "--detach", run.path, against or base_sha,
            step="adding the base worktree", read=False)
    output = os.path.join(run.tmp, "output.txt")
    if tests:
        if head_tests:
            written = copy_head_tests(run, head, tests)
            if head_helpers:
                copied = copy_head_helpers(run, head, written)
                print(f"head helpers on {label}: " + (" ".join(copied) if copied else
                      f"none ({where} has each module the head's test files import from "
                      f"their directories)"), flush=True)
        path = test_directories(run.path, tests)
        if template is None:
            ids = [unittest_id(test) for test in tests]
            test_command = [sys.executable, "-m", "unittest", *ids]
        else:
            expanded = template.replace(IDS, " ".join(shlex.quote(test) for test in tests))
            print(f"tests on {label} run with {REVIEW_KEY}: `{expanded}`", flush=True)
            test_command = ["bash", "-c", expanded]
        code = run_in_group(run, test_command, run.path, output,
                            f"running the tests on {where}", path=path)
        missing = missing_modules(output, tests) if code != 0 else []
        failed_import = import_failure(output) if code != 0 and not missing else None
        if code == 0:
            print(f"tests on {label}: passed ({' '.join(tests)})", flush=True)
        elif missing:
            status = 1
            print(f"tests on {label}: MISSING MODULE {', '.join(missing)} "
                  f"({' '.join(tests)}): it cannot import on {where}, so no assertion ran "
                  f"there; exit {code}, last lines:", flush=True)
            for line in tail(output):
                print(f"  | {line}", flush=True)
            if head_tests and not head_helpers:
                for helper in added_helpers(run, head, tests, missing):
                    print(f"note: the head adds {helper}, which the base lacks: rerun with "
                          f"--head-tests --head-helpers to run the head's new helpers with "
                          f"the base's code", flush=True)
        elif failed_import is not None:
            status = 1
            modules, message = failed_import
            print(f"tests on {label}: IMPORT ERROR {', '.join(modules)} ({' '.join(tests)}): "
                  f"the test module could not import on {where} (ImportError: {message}), so "
                  f"no assertion ran there; exit {code}, last lines:", flush=True)
            for line in tail(output):
                print(f"  | {line}", flush=True)
        else:
            status = 1
            print(f"tests on {label}: FAILED, exit {code} ({' '.join(tests)}); last lines:",
                  flush=True)
            for line in tail(output):
                print(f"  | {line}", flush=True)
        if code != 0 and template is None:
            for note in shadowed_packages(run, tests, path):
                print(f"note: {note}", flush=True)
    if gate is not None:
        code = run_in_group(run, ["bash", "-c", command], run.path, output,
                            f"running {gate} on {where}")
        if code == 0:
            print(f"gate {gate} on {label}: passed (`{command}`)", flush=True)
        else:
            status = 1
            print(f"gate {gate} on {label}: FAILED, exit {code} (`{command}`); last lines:",
                  flush=True)
            for line in tail(output):
                print(f"  | {line}", flush=True)
    return status


def main(argv=None, clock=time.monotonic):
    argv = sys.argv[1:] if argv is None else list(argv)
    if "--help" in argv or "-h" in argv:
        print(__doc__.strip())
        return 0
    try:
        pr, head, tests, gate, timeout, head_tests, head_helpers, against = parse_args(argv)
        check_checkout_paths(tests, os.getcwd())
    except UsageError as error:
        print(f"Error: {error}", file=sys.stderr)
        print(USAGE, file=sys.stderr)
        return 3

    run = Run(timeout, clock)
    previous = {signum: signal.signal(signum, run.on_signal) for signum in SIGNALS}
    status, left_behind = 3, []
    try:
        try:
            status = check(run, pr, head, tests, gate, head_tests, head_helpers, against)
            where = "the base" if against is None else against
            print("result: " + (f"clean, and every check passed on {where}" if status == 0
                                else f"a conflict or a failure on {where} (above)"))
        except TimeBound as error:
            status = 2
            print(f"TIMEOUT: the {timeout} s bound ran out while {error}; that step did not "
                  f"finish", flush=True)
        except HelperError as error:
            print(f"Error: {error}", file=sys.stderr)
    except Interrupted as error:  # also when it arrives in one of the handlers above
        status = 3
        print(f"Error: interrupted by {error}", file=sys.stderr)
    except Exception as error:  # noqa: BLE001 - every error exits 3, after the removal
        status = 3
        print(f"Error: unexpected {type(error).__name__}: {error}", file=sys.stderr)
    finally:
        run.cleaning = True  # from here a signal is ignored, so the removal finishes
        left_behind = remove(run)
        for signum, handler in previous.items():
            signal.signal(signum, handler)
    if left_behind:
        print(f"Error: could not remove {left_behind[0]}: remove it with "
              f"`git worktree remove --force <path>`", file=sys.stderr)
        return 3
    return status


if __name__ == "__main__":
    sys.exit(main())
