#!/usr/bin/env python3
"""Run a test directory's modules as parallel `python3 -m unittest` processes (#1610).

A serial `python3 -m unittest discover -s <dir>` takes the sum of its modules' times; this
runner starts each `test*.py` module of the directory in its own process, at most `-j` at a
time, so a suite finishes in about the time of its slowest module. Standard library only.

    python3 scripts/run_tests.py -s .agents/policy/tests
    python3 scripts/run_tests.py -s tests -j 4 --durations .test-durations.json
    python3 scripts/run_tests.py -s tests --pattern 'test_install_*.py' --exclude 'test_install_u*'

Each module runs as `python3 -m unittest -v <module>` from the current directory with the test
directory first on `PYTHONPATH`, as `discover -s <dir>` imports it, in its own process group.
The runner prints one line per module as it ends (result, seconds, tests run, module), then
an excerpt of each module that did not pass, then a `total:` and a `slowest:` line.
A module that skipped tests ends its line with their count and each distinct reason, after
two spaces, so a skip never passes silently (#1676):

      ok           2.3s    41 tests  test_ci_workflow.py  (1 skipped: PyYAML is not installed)

`--quiet` leaves out the line of a module whose result is `ok` without a skip; the line of
every other module, the excerpts, and the `total:` and `slowest:` lines still print (#1856).

The excerpt of a failing module, in quiet mode or not, is at most 60 lines (EXCERPT_LINES)
under a `==== <module> (<result>) ====` header: its `FAIL:` and `ERROR:` blocks and its
`Ran N tests` summary, never the lines of passing tests; when the blocks do not fit, each
keeps its first line, then its last line (the exception message), then the lines after its
first, as many from each as fit, and one line counts what was cut. A module
without such a block (`TIMEOUT`, most `UNPARSED`) shows its last lines. A `full output:
<path>` line then names the log file that holds the complete `-v` output of every failing
module: the runner creates it with a unique name in the system temporary directory
(`tempfile.mkstemp`, which honours `TMPDIR`), never in the checkout, and only when a module
failed. When it cannot write the file, or the temporary directory is the current directory
or under the checkout (tempfile's last resort, or a relative `TMPDIR`), it says so on stderr
and prints the full output.

A run in which a module fails ends, after the `total:` and `slowest:` lines, with a
`failing tests: <n>` line and each failing test id under it, by module name: at most 20
(FAILING_IDS), then `and <n> more`. A module that cannot import is named by its module, and a
module without a `FAIL:` or `ERROR:` block as `<module> (<result>)`. So output cut from the
top still names every failing test (#1789). A run without a failure prints no such line.

The default `-j` is the smallest of the CPU affinity, the cgroup CPU quota (v2 `cpu.max`, or
v1 `cpu.cfs_quota_us` over `cpu.cfs_period_us`, rounded up) and `os.cpu_count()`, at least
1: a container's affinity lists every host CPU even when its quota allows two (#1612). The
`total:` line names the `-j` and its source: `option`, `affinity`, `cpu quota`, `cpu_count`, or `fallback`
(1, when none of them is known).

A module's result comes from the last `Ran N tests` line and the status line after it:
`ok`, `skipped` (every test skipped), `no tests`, `FAILED`, `TIMEOUT` (killed after
`--timeout` seconds, with its process group), or `UNPARSED` (no summary, or a status that
disagrees with the exit code). `FAILED`, `TIMEOUT` and `UNPARSED` fail the run.

`--durations <file>` reads the seconds of an earlier run (a JSON object of module name to
seconds) and starts the longest modules first, modules it does not know before them; it then
rewrites the file with this run's times. Without it, modules start in name order.

Exit status: 0 when no module failed, 1 when one failed, 2 on a usage error (no such
directory, no module selected, a bad option).
"""
import argparse
import ast
import fnmatch
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

POLL_SECONDS = 0.05
RAN = re.compile(r"^Ran (\d+) tests? in [\d.]+s$")
STATUS = re.compile(r"^(OK|FAILED|NO TESTS RAN)(?: \((.*)\))?$")
SKIPPED = re.compile(r"\bskipped=(\d+)")
# A verbose unittest line ends with `skipped <repr of the reason>`.
SKIP_REASON = re.compile(r"\bskipped ('(?:[^'\\]|\\.)*'|\"(?:[^\"\\]|\\.)*\")$")
FAILING = ("FAILED", "TIMEOUT", "UNPARSED")
# The most lines printed under a failing module's header (#1856); the rest is in the log.
EXCERPT_LINES = 60
LOG_PREFIX = "full output: "
# unittest opens each failure or error with a line of `=` and its `FAIL:` or `ERROR:` line,
# and a line of `-` under it; another line of `-` comes before `Ran N tests`.
BLOCK_RULE = "=" * 70
SUMMARY_RULE = "-" * 70
BLOCK_HEAD = re.compile(r"^(FAIL|ERROR): ")
# The failing test ids printed after the totals (#1789); the rest are counted.
FAILING_IDS = 20
# The id unittest gives a module it could not import.
FAILED_IMPORT = "unittest.loader._FailedTest."
CGROUP_V2 = Path("/sys/fs/cgroup/cpu.max")
CGROUP_V1 = (Path("/sys/fs/cgroup/cpu/cpu.cfs_quota_us"),
             Path("/sys/fs/cgroup/cpu/cpu.cfs_period_us"))


class Terminated(Exception):
    """SIGTERM reached the runner: kill the running modules as on Ctrl-C."""


def terminate(signum, frame):
    raise Terminated()


def read_fields(path):
    """The whitespace-separated fields of a file, or None when it cannot be read."""
    try:
        return path.read_text(encoding="ascii").split()
    except (OSError, UnicodeDecodeError):
        return None


def cpu_quota(v2=CGROUP_V2, v1=CGROUP_V1):
    """The CPUs the cgroup quota allows, rounded up, or None for no (readable) limit.

    cgroup v2 `cpu.max` holds `<quota> <period>`, or `max <period>` for no limit; cgroup v1
    holds the quota (-1 for no limit) and the period in two files. A file that is absent,
    unreadable or malformed sets no limit.
    """
    fields = read_fields(v2)
    if fields is None:
        quota, period = read_fields(v1[0]), read_fields(v1[1])
        fields = quota + period if quota is not None and period is not None else []
    if len(fields) != 2:
        return None
    try:
        quota, period = int(fields[0]), int(fields[1])
    except ValueError:
        return None  # `max`, or a malformed value
    if quota <= 0 or period <= 0:
        return None
    return -(-quota // period)


def default_jobs(v2=CGROUP_V2, v1=CGROUP_V1):
    """(jobs, source): the smallest of the affinity, the cgroup quota and cpu_count, at least 1.

    A container's affinity mask lists every host CPU even when a cgroup quota caps it (#1612),
    so the quota counts too. The source names the count that won.
    """
    counts = []
    if hasattr(os, "sched_getaffinity"):
        counts.append((len(os.sched_getaffinity(0)), "affinity"))
    quota = cpu_quota(v2, v1)
    if quota is not None:
        counts.append((quota, "cpu quota"))
    if os.cpu_count():
        counts.append((os.cpu_count(), "cpu_count"))
    if not counts:
        return 1, "fallback"
    jobs, source = min(counts, key=lambda count: count[0])
    return max(jobs, 1), source


def parse_args(argv):
    parser = argparse.ArgumentParser(
        description="Run a test directory's modules as parallel unittest processes.")
    parser.add_argument("-s", "--start-directory", required=True, type=Path,
                        help="the directory that holds the test modules")
    parser.add_argument("-j", "--jobs", type=int, default=None,
                        help="modules run at once (default: the smallest of the CPU "
                             "affinity, the cgroup CPU quota and the CPU count, here "
                             "{} from {})".format(*default_jobs()))
    parser.add_argument("--pattern", action="append", default=None,
                        help="glob of module file names to run (repeatable; default test*.py)")
    parser.add_argument("--exclude", action="append", default=[],
                        help="glob of module file names to leave out (repeatable)")
    parser.add_argument("--durations", type=Path, default=None,
                        help="JSON file of each module's seconds: start the longest first, "
                             "then rewrite it with this run's times")
    parser.add_argument("--timeout", type=float, default=None,
                        help="seconds after which a module's process group is killed")
    parser.add_argument("--quiet", action="store_true",
                        help="leave out the line of a module that passed without a skip. "
                             "In any mode, a failing module prints at most "
                             f"{EXCERPT_LINES} lines, its FAIL and ERROR blocks and summary, "
                             "then the path of a log file in the system temporary directory "
                             "that holds its full output")
    args = parser.parse_args(argv)
    if args.jobs is not None and args.jobs < 1:
        parser.error("-j must be 1 or more")
    if args.timeout is not None and args.timeout <= 0:
        parser.error("--timeout must be more than 0")
    return args


def select(directory, patterns, excludes):
    """The module file names of `directory` that match a pattern and no exclude, by name."""
    return sorted(path.name for path in directory.iterdir()
                  if path.is_file() and path.suffix == ".py"
                  and any(fnmatch.fnmatchcase(path.name, p) for p in patterns)
                  and not any(fnmatch.fnmatchcase(path.name, e) for e in excludes))


def read_durations(path):
    """The seconds an earlier run recorded, or {} when the file is absent or unreadable."""
    if path is None or not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        print(f"warning: {path}: {error}; modules start in name order", file=sys.stderr)
        return {}
    if not isinstance(data, dict):
        print(f"warning: {path} is not a JSON object; modules start in name order",
              file=sys.stderr)
        return {}
    return {k: float(v) for k, v in data.items() if isinstance(v, (int, float))}


def order(modules, durations):
    """Name order without durations; else unknown modules first, then the longest first."""
    if not durations:
        return list(modules)
    return sorted(modules, key=lambda m: (m in durations, -durations.get(m, 0.0), m))


def classify(output, returncode):
    """(result, tests run) from a module's output and exit code."""
    lines = [line.rstrip() for line in output.splitlines()]
    ran_at = max((i for i, line in enumerate(lines) if RAN.match(line)), default=None)
    if ran_at is None:
        return "UNPARSED", None
    ran = int(RAN.match(lines[ran_at]).group(1))
    status = next((STATUS.match(line) for line in lines[ran_at + 1:] if STATUS.match(line)),
                  None)
    if status is None:
        return "UNPARSED", ran
    word, detail = status.group(1), status.group(2) or ""
    if word == "FAILED":
        return "FAILED", ran
    if word == "NO TESTS RAN" or ran == 0:
        # Python 3.12 exits 5 on no tests; 3.11 prints OK and exits 0.
        return ("no tests", ran) if returncode in (0, 5) else ("UNPARSED", ran)
    if returncode != 0:
        return "UNPARSED", ran
    skipped = SKIPPED.search(detail)
    if skipped and int(skipped.group(1)) >= ran:
        return "skipped", ran
    return "ok", ran


def skip_note(output):
    """`(N skipped: reason; other reason)` for a module that skipped tests, else "" (#1676).

    N is the `skipped=N` of the status line after the last `Ran N tests`; the reasons are
    the distinct ones of the verbose `... skipped '<reason>'` lines, in the order they
    first appear. A count with no readable reason prints as `(N skipped)`.
    """
    lines = [line.rstrip() for line in output.splitlines()]
    ran_at = max((i for i, line in enumerate(lines) if RAN.match(line)), default=None)
    if ran_at is None:
        return ""
    status = next((STATUS.match(line) for line in lines[ran_at + 1:] if STATUS.match(line)),
                  None)
    skipped = SKIPPED.search(status.group(2) or "") if status else None
    if not skipped or int(skipped.group(1)) == 0:
        return ""
    reasons = []
    for line in lines[:ran_at]:
        match = SKIP_REASON.search(line)
        if match:
            try:
                reason = ast.literal_eval(match.group(1))
            except (ValueError, SyntaxError):
                continue  # not a reason unittest wrote
            if isinstance(reason, str) and reason not in reasons:
                reasons.append(reason)
    count = skipped.group(1)
    return f"({count} skipped: {'; '.join(reasons)})" if reasons else f"({count} skipped)"


def blocks_and_summary(lines):
    """(blocks, summary) of a module's output lines (#1856).

    Each block is one `FAIL:` or `ERROR:` line and its traceback, without unittest's rule
    lines or trailing blank lines; the summary is the last `Ran N tests` line and the
    status line after it. Both are empty when the output has none.
    """
    ran_at = max((i for i, line in enumerate(lines) if RAN.match(line)), default=None)
    end = len(lines) if ran_at is None else ran_at
    starts = [i for i in range(end - 1)
              if lines[i] == BLOCK_RULE and BLOCK_HEAD.match(lines[i + 1])]
    blocks = []
    for n, start in enumerate(starts):
        body = lines[start + 1:starts[n + 1] if n + 1 < len(starts) else end]
        # The rule under the header; a docstring line may come between them.
        if SUMMARY_RULE in body:
            body.remove(SUMMARY_RULE)
        while len(body) > 1 and body[-1] in ("", SUMMARY_RULE):
            body.pop()
        blocks.append(body)
    summary = []
    if ran_at is not None:
        summary.append(lines[ran_at])
        summary.extend(line for line in lines[ran_at + 1:] if STATUS.match(line))
        del summary[2:]
    return blocks, summary


def allot(sizes, budget):
    """Lines to keep of each block: one from each in turn while the budget lasts, so every
    block keeps its first line before any keeps a second."""
    take = [0] * len(sizes)
    while budget > 0 and any(t < s for t, s in zip(take, sizes)):
        for i, size in enumerate(sizes):
            if budget > 0 and take[i] < size:
                take[i] += 1
                budget -= 1
    return take


def keep(block, count):
    """`count` lines of a block: when it is cut and keeps two or more, its first lines and
    its last line, the exception message, which a reader needs most (#1856)."""
    if count >= len(block) or count < 2:
        return block[:count]
    return block[:count - 1] + block[-1:]


def excerpt(output, limit=EXCERPT_LINES):
    """At most `limit` lines of a failing module's output (#1856).

    With a `FAIL:` or `ERROR:` block, the blocks and the summary and nothing else, so no line
    of a passing test; when they do not fit, as many lines of each block as allot gives it
    (keep: its first line, then its last line, then the lines after the first), one line
    that counts the lines cut, and the summary. Without a block, the last lines.
    """
    lines = output.rstrip().splitlines()
    blocks, summary = blocks_and_summary(lines)
    if not blocks:
        if len(lines) <= limit:
            return lines
        return ([f"[... {len(lines) - limit + 1} earlier lines are in the log file]"]
                + lines[len(lines) - limit + 1:])
    whole = sum(len(block) for block in blocks)
    if whole + len(summary) <= limit:
        return [line for block in blocks for line in block] + summary
    take = allot([len(block) for block in blocks], limit - len(summary) - 1)
    kept = [line for block, count in zip(blocks, take) for line in keep(block, count)]
    return (kept + [f"[... {whole - len(kept)} more lines of these blocks are in the log file]"]
            + summary)


def failing_ids(module, result, output):
    """The ids of a failing module's failing tests, in order, each once (#1789).

    Each `FAIL:` or `ERROR:` block names one: `FAIL: test_x (mod.Class.test_x)` gives
    `mod.Class.test_x` (Python before 3.11 writes `(mod.Class)`, so the name is added); a
    module that cannot import, unittest's `_FailedTest`, gives the module's name. A module
    without such a block, such as a `TIMEOUT`, gives `<module> (<result>)`.
    """
    blocks, _ = blocks_and_summary(output.rstrip().splitlines())
    ids = []
    for block in blocks:
        head = BLOCK_HEAD.sub("", block[0], count=1)
        name, _, rest = head.partition(" (")
        dotted = rest.split(")", 1)[0] if rest else ""
        if not dotted:
            found = head
        elif dotted.startswith(FAILED_IMPORT):
            found = dotted[len(FAILED_IMPORT):]
        elif dotted.rsplit(".", 1)[-1] == name:
            found = dotted
        else:
            found = f"{dotted}.{name}"
        if found not in ids:
            ids.append(found)
    return ids or [f"{module} ({result})"]


def failing_lines(failures, limit=FAILING_IDS):
    """The lines that end a failed run (#1789): a count, then each failing test id by module
    name, at most `limit`, then how many more there are."""
    ids = [found for module, result, output in sorted(failures)
           for found in failing_ids(module, result, output)]
    lines = [f"failing tests: {len(ids)}"] + [f"  {found}" for found in ids[:limit]]
    if len(ids) > limit:
        lines.append(f"  and {len(ids) - limit} more")
    return lines


def log_directory():
    """The system temporary directory as an absolute path, outside the checkout (#1856).

    tempfile.gettempdir() falls back to the current directory when no temporary directory is
    writable, and a relative TMPDIR names one under it, so the directory is resolved and an
    OSError refuses one that is the current directory or under the checkout's top: the
    nearest of the current directory and its parents that holds `.git`, else the current
    directory itself.
    """
    cwd = Path.cwd().resolve()
    directory = Path(tempfile.gettempdir()).resolve()
    top = next((path for path in (cwd, *cwd.parents) if (path / ".git").exists()), cwd)
    if directory.is_relative_to(top):
        raise OSError(f"the temporary directory {directory} is inside the checkout {top}")
    return directory


def write_log(failures):
    """Write the full output of each failing module to a new file and return its path.

    `failures` holds (module, result, output). The file gets a unique name in the system
    temporary directory (`tempfile.mkstemp` in log_directory()), never in the checkout and
    never a path a caller names (#1856); an OSError reaches the caller. A write that fails
    removes the partial file, or names it in the error when it cannot be removed.
    """
    handle, path = tempfile.mkstemp(prefix="run_tests-", suffix=".log", dir=log_directory())
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as log:
            for module, result, output in failures:
                log.write(f"==== {module} ({result}) ====\n{output.rstrip()}\n\n")
    except OSError as error:
        try:
            os.unlink(path)
        except OSError as unlink_error:
            raise OSError(f"{error}; the partial file {path} remains ({unlink_error})") \
                from error
        raise
    return path


class Job:
    """One module's process, its output file, and its start time."""

    def __init__(self, module, directory, log):
        env = dict(os.environ, PYTHONUNBUFFERED="1")
        env["PYTHONPATH"] = os.pathsep.join(
            [str(directory.resolve())] + ([env["PYTHONPATH"]] if env.get("PYTHONPATH") else []))
        self.module = module
        self.log = log
        self.started = time.monotonic()
        self.process = subprocess.Popen(
            [sys.executable, "-m", "unittest", "-v", module[:-3]], env=env, stdin=subprocess.DEVNULL,
            stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
        self.timed_out = False

    def kill(self):
        """Kill the module's whole process group and reap its leader."""
        try:
            os.killpg(self.process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        self.process.wait()

    def output(self):
        self.log.seek(0)
        return self.log.read().decode("utf-8", errors="replace")


def run(modules, directory, jobs, timeout):
    """Run the modules, at most `jobs` at once; yield (module, result, ran, seconds, output)."""
    pending = list(modules)
    running = []
    try:
        while pending or running:
            while pending and len(running) < jobs:
                running.append(Job(pending.pop(0), directory, tempfile.TemporaryFile()))
            time.sleep(POLL_SECONDS)
            for job in list(running):
                elapsed = time.monotonic() - job.started
                if job.process.poll() is None:
                    if timeout is None or elapsed < timeout:
                        continue
                    job.timed_out = True
                    job.kill()
                else:
                    # The leader ended: end anything it left in its group.
                    try:
                        os.killpg(job.process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                running.remove(job)
                output = job.output()
                job.log.close()
                if job.timed_out:
                    _, ran = classify(output, job.process.returncode)
                    yield job.module, "TIMEOUT", ran, elapsed, output
                else:
                    result, ran = classify(output, job.process.returncode)
                    yield job.module, result, ran, elapsed, output
    finally:
        for job in running:
            job.kill()
            job.log.close()


def main(argv=None):
    args = parse_args(sys.argv[1:] if argv is None else argv)
    directory = args.start_directory
    if not directory.is_dir():
        print(f"error: {directory} is not a directory", file=sys.stderr)
        return 2
    patterns = args.pattern or ["test*.py"]
    modules = select(directory, patterns, args.exclude)
    if not modules:
        print(f"error: no module of {directory} matches {patterns}"
              + (f" and no exclude of {args.exclude}" if args.exclude else ""), file=sys.stderr)
        return 2
    jobs, source = (args.jobs, "option") if args.jobs else default_jobs()
    known = read_durations(args.durations)
    began = time.monotonic()
    results = []
    runs = run(order(modules, known), directory, jobs, args.timeout)
    signal.signal(signal.SIGTERM, terminate)
    try:
        for module, result, ran, seconds, output in runs:
            results.append((module, result, ran, seconds, output))
            tests = "-" if ran is None else str(ran)
            note = skip_note(output) if result in ("ok", "skipped") else ""
            if args.quiet and result == "ok" and not note:
                continue
            print(f"  {result:<9}{seconds:8.1f}s {tests:>5} tests  {module}"
                  + (f"  {note}" if note else ""), flush=True)
    except (KeyboardInterrupt, Terminated):
        runs.close()
        print("interrupted: every running module was killed", file=sys.stderr)
        return 130
    wall = time.monotonic() - began
    failures = [(module, result, output) for module, result, _, _, output in results
                if result in FAILING]
    log = None
    if failures:
        try:
            log = write_log(failures)
        except OSError as error:
            print(f"error: cannot write the failure log ({error}); the full output follows",
                  file=sys.stderr)
    for module, result, output in failures:
        lines = output.rstrip().splitlines() if log is None else excerpt(output)
        print("\n".join([f"\n==== {module} ({result}) ===="] + lines
                        + ([f"{LOG_PREFIX}{log}"] if log else [])))
    if args.durations is not None:
        # Modules this run did not select keep their times; deleted modules drop out.
        merged = {m: s for m, s in known.items() if (directory / m).is_file()}
        merged.update({module: round(seconds, 2) for module, _, _, seconds, _ in results})
        args.durations.write_text(json.dumps(dict(sorted(merged.items())), indent=2) + "\n",
                                  encoding="utf-8")
    counts = {}
    for _, result, _, _, _ in results:
        counts[result] = counts.get(result, 0) + 1
    tests = sum(ran or 0 for _, _, ran, _, _ in results)
    summed = sum(seconds for _, _, _, seconds, _ in results)
    tally = ", ".join(f"{counts[r]} {r.lower()}" for r in
                      ("ok", "skipped", "no tests", "FAILED", "TIMEOUT", "UNPARSED") if r in counts)
    print(f"\ntotal: {len(results)} modules, {tests} tests, {wall:.1f}s wall "
          f"({summed:.1f}s summed, -j {jobs} from {source}); {tally}")
    slowest = max(results, key=lambda row: row[3])
    print(f"slowest: {slowest[0]} {slowest[3]:.1f}s")
    if failures:
        print("\n".join(failing_lines(failures)))
    return 1 if any(result in FAILING for _, result, _, _, _ in results) else 0


if __name__ == "__main__":
    sys.exit(main())
