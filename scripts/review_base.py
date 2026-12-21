#!/usr/bin/env python3
"""Check a pull request against its base: the merge, and named tests or a gate on the base.

The design is template ADR 0026. A Reviewer runs the base branch's copy of this file, never the
PR's: it writes `git show origin/<base>:scripts/review_base.py` into a directory from `mktemp -d` and runs
that copy from its worktree (`.claude/agents/reviewer.md`). The file is one standard-library
script that imports nothing from `scripts/`, so that one copy runs.

Usage:
  review_base.py <pr> --head <sha> [--test <id>]... [--head-tests]
                 [--gate lint_command|test_command] [--timeout <seconds>]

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
    `<mkdtemp(prefix="review-base-")>/base` that it removes on every exit it can see.

It writes only that worktree (the head's test files with --head-tests among it, and its
`.git/worktrees/` entry), the base's remote-tracking ref,
and the unreferenced objects `git merge-tree --write-tree` stores. Every git call runs with
`core.hooksPath=/dev/null` and no pager. Checkout filters are not disabled (a residual risk, as
for the Reviewer's own checkout).

Exit codes:
  0  the head merges cleanly and every named test or gate passed on the base
  1  a conflict, or a test or gate that failed on the base (named)
  2  the time bound ran out (the unfinished step is named)
  3  invalid input, a failed gh or git call, an unreadable configuration value, an interrupting
     signal, or a worktree that could not be removed (its path is named)
"""
import json
import os
import re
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
         "[--head-tests] [--gate lint_command|test_command] [--timeout <seconds>]")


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
    """(pr, head, tests, gate, timeout, head_tests) from `argv`, or UsageError."""
    pr, head, gate, timeout, tests, head_tests = None, None, None, None, [], False
    seen = set()
    words = list(argv)
    index = 0
    while index < len(words):
        word = words[index]
        if word == "--head-tests":
            if head_tests:
                raise UsageError("--head-tests is given more than once")
            head_tests = True
            index += 1
        elif word in ("--head", "--test", "--gate", "--timeout"):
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
    files = {}
    for test in paths:
        files.setdefault(unittest_id(test).split(".")[0], set()).add(test_path(test)[0])
    clash = next((module for module, names in files.items() if len(names) > 1), None)
    if clash is not None:
        raise UsageError(f"two --test paths name files that import as the module {clash}")
    return (pr, head, tests, gate, DEFAULT_TIMEOUT if timeout is None else timeout,
            head_tests)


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


def base_config_value(run, base_sha, key):
    """`key` from the base commit's `.agents/config.json`, or HelperError."""
    out = run.git("show", f"{base_sha}:.agents/config.json",
                  step="reading the base's configuration").stdout
    try:
        config = json.loads(out)
    except ValueError:
        raise HelperError("the base's .agents/config.json is not JSON") from None
    value = config.get(key) if isinstance(config, dict) else None
    if not isinstance(value, str) or not value.strip() or PLACEHOLDER.fullmatch(value.strip()):
        raise HelperError(f"{key} in the base's .agents/config.json is empty, a placeholder, "
                          f"or not a string: {value!r}")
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


def copy_head_tests(run, head, tests):
    """Write the head's copy of each test path's file into the base worktree (#1133). The
    head's entry must be a regular file, and no component of its path in the base worktree a
    symlink, so the write stays inside the worktree."""
    step = "copying the head's test files"
    for test in tests:
        file = test_path(test)[0]
        listed = run.git("ls-tree", "-z", head, "--", file, step=step).stdout
        mode, _, rest = listed.partition(" ")
        if mode not in ("100644", "100755") or not rest.startswith("blob "):
            raise HelperError(f"--head-tests: {file} is not a regular file in the head {head}")
        parts = file.split("/")
        for end in range(1, len(parts) + 1):
            if os.path.islink(os.path.join(run.path, *parts[:end])):
                raise HelperError(f"--head-tests: {'/'.join(parts[:end])} is a symlink in "
                                  f"the base")
        content = run.git("cat-file", "blob", f"{head}:{file}", step=step).stdout
        target = os.path.join(run.path, *parts)
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with open(target, "w", encoding="utf-8") as handle:
            handle.write(content)


def check(run, pr, head, tests, gate, head_tests=False):
    """Print the checks; return 0 or 1 (exit codes 2 and 3 are raised)."""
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
    old_mask = signal.pthread_sigmask(signal.SIG_BLOCK, SIGNALS)
    try:
        run.tmp = tempfile.mkdtemp(prefix=PREFIX)
        run.path = os.path.join(run.tmp, "base")
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, old_mask)
    run.git("worktree", "add", "--quiet", "--detach", run.path, base_sha,
            step="adding the base worktree", read=False)
    output = os.path.join(run.tmp, "output.txt")
    if tests:
        if head_tests:
            copy_head_tests(run, head, tests)
        path = test_directories(run.path, tests)
        ids = [unittest_id(test) for test in tests]
        code = run_in_group(run, [sys.executable, "-m", "unittest", *ids], run.path, output,
                            "running the tests on the base", path=path)
        if code == 0:
            print(f"tests on base: passed ({' '.join(tests)})", flush=True)
        else:
            status = 1
            print(f"tests on base: FAILED, exit {code} ({' '.join(tests)}); last lines:",
                  flush=True)
            for line in tail(output):
                print(f"  | {line}", flush=True)
            for note in shadowed_packages(run, tests, path):
                print(f"note: {note}", flush=True)
    if gate is not None:
        code = run_in_group(run, ["bash", "-c", command], run.path, output,
                            f"running {gate} on the base")
        if code == 0:
            print(f"gate {gate} on base: passed (`{command}`)", flush=True)
        else:
            status = 1
            print(f"gate {gate} on base: FAILED, exit {code} (`{command}`); last lines:",
                  flush=True)
            for line in tail(output):
                print(f"  | {line}", flush=True)
    return status


def main(argv=None, clock=time.monotonic):
    try:
        pr, head, tests, gate, timeout, head_tests = parse_args(
            sys.argv[1:] if argv is None else argv)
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
            status = check(run, pr, head, tests, gate, head_tests)
            print("result: " + ("clean, and every check passed on the base" if status == 0
                                else "a conflict or a failure on the base (above)"))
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
