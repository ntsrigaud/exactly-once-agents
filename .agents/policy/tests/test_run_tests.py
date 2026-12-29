"""Tests for scripts/run_tests.py, which runs a test directory's modules in parallel (#1610).

Each test drives the runner on a small temporary test directory (a passing module, a failing
one, a skipped one, a slow one for `--timeout`), never on the real suites, so the module stays
fast. The modules log their start and end times to the file `RUN_TESTS_LOG` names, which shows
how many ran at once and in what order they started.

Run: python3 -m unittest discover -s .agents/policy/tests -p 'test_run_tests.py' -v
"""
import contextlib
import importlib.util
import io
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "scripts" / "run_tests.py"

# A module that logs `start` and `end` lines with its name and the time around a short sleep.
LOGGED = textwrap.dedent('''\
    import os, time, unittest

    def log(event):
        with open(os.environ["RUN_TESTS_LOG"], "a") as f:
            f.write(f"{{event}} {name} {{time.monotonic()}}\\n")

    class T(unittest.TestCase):
        def test_it(self):
            log("start")
            time.sleep({sleep})
            log("end")
    ''')

PASSING = textwrap.dedent('''\
    import unittest
    from helper_mod import VALUE

    class T(unittest.TestCase):
        def test_one(self):
            print("PASS-NOISE")
            self.assertEqual(VALUE, 42)

        def test_two(self):
            self.assertTrue(True)
    ''')

FAILING = textwrap.dedent('''\
    import unittest

    class T(unittest.TestCase):
        def test_ok(self):
            pass

        def test_bad(self):
            print("FAIL-MARKER")
            self.assertEqual(1, 2)
    ''')

SKIPPED = textwrap.dedent('''\
    import unittest

    @unittest.skip("not on this host")
    class T(unittest.TestCase):
        def test_one(self):
            pass

        def test_two(self):
            pass
    ''')

# One passing test and two skipped ones, with two distinct reasons (#1676).
PARTLY_SKIPPED = textwrap.dedent('''\
    import unittest

    class T(unittest.TestCase):
        def test_runs(self):
            pass

        @unittest.skip("PyYAML is not installed")
        def test_needs_yaml(self):
            pass

        @unittest.skip("slow tier: set TEST_TIER=slow")
        def test_slow(self):
            pass

        @unittest.skip("PyYAML is not installed")
        def test_needs_yaml_too(self):
            pass
    ''')

# Starts a grandchild in its own process group, records its pid, then hangs.
SLOW = textwrap.dedent('''\
    import os, subprocess, sys, time, unittest

    class T(unittest.TestCase):
        def test_hang(self):
            child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
            with open(os.environ["RUN_TESTS_PID"], "w") as f:
                f.write(str(child.pid))
            print("PARTIAL-OUTPUT", flush=True)
            time.sleep(60)
    ''')

# Leaves the process at import with no unittest summary at all.
SILENT = "import os\nos._exit(0)\n"

# A module without a test: its result is `no tests`.
EMPTY = "import unittest\n"

# One failing test among 200 passing ones (#1856): the excerpt shows the failure, not the
# 200 `... ok` lines.
MANY_PASSING_ONE_FAILING = textwrap.dedent('''\
    import unittest

    class T(unittest.TestCase):
        def test_bad(self):
            print("BAD-MARKER")
            self.assertEqual("left", "right")

    for i in range(200):
        setattr(T, f"test_pass_{i:03}", lambda self: None)
    ''')

# `{count}` failing tests, each with a message of `{length}` lines, beside a passing one.
MANY_FAILING = textwrap.dedent('''\
    import unittest

    class T(unittest.TestCase):
        def test_passes(self):
            pass

    def make(n):
        def test(self):
            self.fail("\\n".join(f"detail {{n}}.{{i}}" for i in range({length})))
        return test

    for n in range({count}):
        setattr(T, f"test_bad_{{n:02}}", make(n))
    ''')


def load_runner():
    spec = importlib.util.spec_from_file_location("run_tests", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def alive(pid):
    """True while `pid` runs; a zombie waiting for its reaper counts as gone."""
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except FileNotFoundError:
        return False
    return stat.rsplit(")", 1)[1].split()[0] != "Z"


class RunnerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="run-tests-"))
        self.addCleanup(self._cleanup)
        self.dir = self.tmp / "suite"
        self.dir.mkdir()
        self.log = self.tmp / "log.txt"
        self.log.touch()
        # Outside the runner's working directory (self.tmp), as /tmp is outside a checkout.
        self.systmp = Path(tempfile.mkdtemp(prefix="run-tests-systmp-"))

    def _cleanup(self):
        shutil.rmtree(self.tmp)
        shutil.rmtree(self.systmp)

    def section(self, output, module):
        """(excerpt lines, log path) printed for a failing module (#1856): the lines after its
        `==== <module> (<result>) ====` header up to the line that names the log file."""
        lines = output.splitlines()
        heads = [i for i, line in enumerate(lines)
                 if line.startswith(f"==== {module} (") and line.endswith(") ====")]
        self.assertEqual(len(heads), 1, f"{module} has no single section in:\n{output}")
        ends = [i for i in range(heads[0] + 1, len(lines))
                if lines[i].startswith(self.LOG_PREFIX)]
        self.assertTrue(ends, f"{module} has no log line in:\n{output}")
        return lines[heads[0] + 1:ends[0]], Path(lines[ends[0]][len(self.LOG_PREFIX):])

    LOG_PREFIX = "full output: "

    def write(self, name, text):
        (self.dir / name).write_text(text)

    def write_logged(self, name, sleep=0.0):
        self.write(name, LOGGED.format(name=name, sleep=sleep))

    def run_runner(self, *args, timeout=60, tmpdir=None):
        env = dict(os.environ, RUN_TESTS_LOG=str(self.log),
                   RUN_TESTS_PID=str(self.tmp / "pid.txt"))
        # The failure log goes to the system temporary directory (#1856): a private one
        # here, so a test reads it and its cleanup removes it.
        env["TMPDIR"] = str(tmpdir or self.systmp)
        return subprocess.run([sys.executable, str(SCRIPT), *args], cwd=self.tmp, env=env,
                              capture_output=True, text=True, timeout=timeout, check=False)

    def events(self):
        rows = [line.split() for line in self.log.read_text().splitlines()]
        return [(event, name, float(at)) for event, name, at in rows]

    def max_concurrent(self):
        running = peak = 0
        for event, _, _ in sorted(self.events(), key=lambda row: row[2]):
            running += 1 if event == "start" else -1
            peak = max(peak, running)
        return peak

    def started(self):
        return [name for event, name, _ in self.events() if event == "start"]

    def line_of(self, output, module):
        # The module follows `tests`; a skip note may follow it (#1676).
        lines = [line for line in output.splitlines() if f" tests  {module}" in line
                 and (line.rstrip().endswith(" " + module) or f"{module}  (" in line)]
        self.assertEqual(len(lines), 1, f"{module} has no single result line in:\n{output}")
        return lines[0]


class ParallelRunTest(RunnerTest):
    """AC1: each module once, in its own process, at most -j at a time; exit 0 or 1."""

    def test_each_module_runs_once_and_a_clean_run_exits_0(self):
        for name in ("test_a.py", "test_b.py", "test_c.py"):
            self.write_logged(name)
        result = self.run_runner("-s", "suite", "-j", "2")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(sorted(self.started()), ["test_a.py", "test_b.py", "test_c.py"])

    def test_at_most_j_modules_run_at_once(self):
        for name in ("test_a.py", "test_b.py", "test_c.py"):
            self.write_logged(name, sleep=0.8)
        result = self.run_runner("-s", "suite", "-j", "2")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.max_concurrent(), 2)

    def test_j_1_runs_one_module_at_a_time(self):
        for name in ("test_a.py", "test_b.py"):
            self.write_logged(name, sleep=0.3)
        result = self.run_runner("-s", "suite", "-j", "1")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.max_concurrent(), 1)

    def test_a_module_imports_a_helper_of_its_directory(self):
        self.write("helper_mod.py", "VALUE = 42\n")
        self.write("test_pass.py", PASSING)
        result = self.run_runner("-s", "suite")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("helper_mod.py", result.stdout)

    def test_a_failing_module_exits_1(self):
        self.write_logged("test_a.py")
        self.write("test_fail.py", FAILING)
        result = self.run_runner("-s", "suite")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("FAILED", self.line_of(result.stdout, "test_fail.py"))

    def test_an_erroring_module_exits_1(self):
        self.write("test_err.py", "import no_such_module_here\n")
        result = self.run_runner("-s", "suite")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("No module named", result.stdout)

    def test_output_without_a_summary_counts_as_failed(self):
        self.write("test_silent.py", SILENT)
        result = self.run_runner("-s", "suite")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertNotIn(" ok ", self.line_of(result.stdout, "test_silent.py"))

    def test_a_skipped_module_is_reported_as_skipped_not_passed(self):
        self.write("test_skip.py", SKIPPED)
        result = self.run_runner("-s", "suite")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        line = self.line_of(result.stdout, "test_skip.py")
        self.assertIn("skipped", line)
        self.assertNotIn(" ok ", line)


class DefaultJobsTest(unittest.TestCase):
    """The default -j: the smallest of the affinity, the cgroup CPU quota and cpu_count (#1612).

    A container limited by a cgroup quota still sees every host CPU in its affinity mask, so
    the quota must cap the default. The cgroup files live in a temporary directory.
    """

    def setUp(self):
        self.runner = load_runner()
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root)
        self.v2 = self.root / "cpu.max"
        self.v1 = (self.root / "cpu.cfs_quota_us", self.root / "cpu.cfs_period_us")

    def quota(self):
        return self.runner.cpu_quota(v2=self.v2, v1=self.v1)

    def jobs(self, affinity=None, cpu_count=20):
        with mock.patch.object(self.runner, "os") as fake_os:
            if affinity is None:
                del fake_os.sched_getaffinity
            else:
                fake_os.sched_getaffinity.return_value = set(range(affinity))
            fake_os.cpu_count.return_value = cpu_count
            return self.runner.default_jobs(v2=self.v2, v1=self.v1)

    def test_a_cgroup_v2_quota_is_quota_over_period_rounded_up(self):
        self.v2.write_text("200000 100000\n")
        self.assertEqual(self.quota(), 2)
        self.v2.write_text("150000 100000\n")
        self.assertEqual(self.quota(), 2)
        self.v2.write_text("50000 100000\n")
        self.assertEqual(self.quota(), 1)

    def test_a_cgroup_v2_max_is_no_limit(self):
        self.v2.write_text("max 100000\n")
        self.assertIsNone(self.quota())

    def test_a_cgroup_v1_quota_is_read_when_v2_is_absent(self):
        self.v1[0].write_text("300000\n")
        self.v1[1].write_text("100000\n")
        self.assertEqual(self.quota(), 3)

    def test_a_cgroup_v1_quota_of_minus_one_is_no_limit(self):
        self.v1[0].write_text("-1\n")
        self.v1[1].write_text("100000\n")
        self.assertIsNone(self.quota())

    def test_no_cgroup_file_is_no_limit(self):
        self.assertIsNone(self.quota())

    def test_a_malformed_or_unreadable_file_is_no_limit(self):
        for text in ("", "garbage", "200000", "0 100000", "200000 0", "-5 100000",
                     "200000 abc", "1 2 3"):
            with self.subTest(v2=text):
                self.v2.write_text(text)
                self.assertIsNone(self.quota())
        self.v2.unlink()
        for quota, period in (("abc", "100000"), ("200000", ""), ("200000", "0")):
            with self.subTest(v1=(quota, period)):
                self.v1[0].write_text(quota)
                self.v1[1].write_text(period)
                self.assertIsNone(self.quota())
        # Only the quota file of v1: no period, so no limit.
        self.v1[1].unlink()
        self.v1[0].write_text("200000")
        self.assertIsNone(self.quota())
        # A directory where the file should be cannot be read.
        self.v1[0].unlink()
        self.v2.mkdir()
        self.assertIsNone(self.quota())

    def test_the_quota_caps_the_affinity_of_a_container(self):
        self.v2.write_text("200000 100000\n")
        self.assertEqual(self.jobs(affinity=20), (2, "cpu quota"))

    def test_without_a_quota_the_affinity_decides(self):
        self.assertEqual(self.jobs(affinity=3), (3, "affinity"))

    def test_the_smallest_source_wins(self):
        self.v2.write_text("800000 100000\n")
        self.assertEqual(self.jobs(affinity=3, cpu_count=20), (3, "affinity"))
        self.assertEqual(self.jobs(affinity=12, cpu_count=4), (4, "cpu_count"))
        self.assertEqual(self.jobs(affinity=12, cpu_count=20), (8, "cpu quota"))

    def test_without_sched_getaffinity_the_cpu_count_decides(self):
        # macOS has no sched_getaffinity.
        self.assertEqual(self.jobs(affinity=None, cpu_count=7), (7, "cpu_count"))

    def test_with_no_source_at_all_one_job(self):
        self.assertEqual(self.jobs(affinity=None, cpu_count=None), (1, "fallback"))

    def test_the_total_line_names_the_jobs_and_their_source(self):
        directory = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, directory)
        (directory / "test_a.py").write_text(
            "import unittest\n\nclass T(unittest.TestCase):\n    def test_x(self):\n"
            "        pass\n")
        for argv, expected in ((["-j", "2"], "-j 2 from option"),
                               ([], "-j {} from {}")):
            with self.subTest(argv=argv):
                result = subprocess.run(
                    [sys.executable, str(SCRIPT), "-s", str(directory)] + argv,
                    capture_output=True, text=True, timeout=60)
                total = [line for line in result.stdout.splitlines()
                         if line.startswith("total:")]
                self.assertEqual(len(total), 1, result.stdout + result.stderr)
                if argv:
                    self.assertIn(expected, total[0])
                else:
                    self.assertIn(expected.format(*self.runner.default_jobs()), total[0])


class ReportTest(RunnerTest):
    """AC2: a line per module and a total; the output of failing modules only."""

    def test_one_line_per_module_and_a_total(self):
        self.write("helper_mod.py", "VALUE = 42\n")
        self.write("test_pass.py", PASSING)
        self.write("test_fail.py", FAILING)
        result = self.run_runner("-s", "suite")
        passed = self.line_of(result.stdout, "test_pass.py")
        self.assertIn(" ok ", passed)
        self.assertRegex(passed, r"\b2 tests\b")
        self.assertRegex(passed, r"\d+\.\d+s")
        self.assertRegex(self.line_of(result.stdout, "test_fail.py"), r"\b2 tests\b")
        total = [line for line in result.stdout.splitlines() if line.startswith("total:")]
        self.assertEqual(len(total), 1, result.stdout)
        self.assertIn("2 modules", total[0])
        self.assertIn("4 tests", total[0])
        self.assertIn("1 failed", total[0])
        self.assertTrue([line for line in result.stdout.splitlines()
                         if line.startswith("slowest:")], result.stdout)

    def test_only_a_failing_module_prints_its_output(self):
        self.write("helper_mod.py", "VALUE = 42\n")
        self.write("test_pass.py", PASSING)
        self.write("test_fail.py", FAILING)
        result = self.run_runner("-s", "suite")
        excerpt, log = self.section(result.stdout, "test_fail.py")
        self.assertIn("AssertionError: 1 != 2", "\n".join(excerpt))
        # What the test printed is in the full output, in the log file (#1856).
        self.assertIn("FAIL-MARKER", log.read_text())
        self.assertNotIn("PASS-NOISE", result.stdout)
        self.assertNotIn("test_pass.py", log.read_text())

    def test_a_module_with_some_skips_shows_their_count_and_reasons(self):
        # #1676 AC2: a skip shows in the summary with its reason, not as a bare `ok`.
        self.write("test_partly.py", PARTLY_SKIPPED)
        result = self.run_runner("-s", "suite")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        line = self.line_of(result.stdout, "test_partly.py")
        self.assertEqual(line.split()[0], "ok", line)
        self.assertRegex(line, r"\b4 tests  test_partly\.py  ")
        self.assertTrue(line.endswith(
            "  (3 skipped: PyYAML is not installed; slow tier: set TEST_TIER=slow)"), line)

    def test_a_module_where_every_test_skips_also_shows_the_reason(self):
        self.write("test_skip.py", SKIPPED)
        result = self.run_runner("-s", "suite")
        line = self.line_of(result.stdout, "test_skip.py")
        self.assertEqual(line.split()[0], "skipped", line)
        self.assertTrue(line.endswith("test_skip.py  (2 skipped: not on this host)"), line)

    def test_a_module_without_skips_prints_no_skip_note(self):
        self.write("helper_mod.py", "VALUE = 42\n")
        self.write("test_pass.py", PASSING)
        result = self.run_runner("-s", "suite")
        line = self.line_of(result.stdout, "test_pass.py")
        self.assertTrue(line.endswith(" tests  test_pass.py"), line)
        self.assertNotIn("skipped", line)


class DurationsTest(RunnerTest):
    """AC3: longest first from --durations, name order without it, the file rewritten."""

    def test_without_durations_modules_start_in_name_order(self):
        for name in ("test_c.py", "test_a.py", "test_b.py"):
            self.write_logged(name)
        result = self.run_runner("-s", "suite", "-j", "1")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.started(), ["test_a.py", "test_b.py", "test_c.py"])

    def test_durations_start_the_longest_first_and_are_rewritten(self):
        for name in ("test_a.py", "test_b.py", "test_c.py"):
            self.write_logged(name)
        durations = self.tmp / "durations.json"
        durations.write_text(json.dumps({"test_a.py": 1.0, "test_b.py": 30.0,
                                         "test_c.py": 5.0, "test_gone.py": 2.0}))
        result = self.run_runner("-s", "suite", "-j", "1", "--durations", "durations.json")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.started(), ["test_b.py", "test_c.py", "test_a.py"])
        written = json.loads(durations.read_text())
        self.assertEqual(sorted(written), ["test_a.py", "test_b.py", "test_c.py"])
        self.assertLess(written["test_b.py"], 30.0)

    def test_a_missing_durations_file_is_written(self):
        self.write_logged("test_a.py")
        result = self.run_runner("-s", "suite", "--durations", "durations.json")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(list(json.loads((self.tmp / "durations.json").read_text())),
                         ["test_a.py"])


class SelectionTest(RunnerTest):
    """AC4: --pattern and --exclude, each repeatable, select the modules."""

    def test_patterns_and_excludes_select_the_modules(self):
        for name in ("test_aa.py", "test_ab.py", "test_ba.py", "test_ca.py", "test_cb.py"):
            self.write_logged(name)
        result = self.run_runner("-s", "suite", "--pattern", "test_a*.py",
                                 "--pattern", "test_c*.py", "--exclude", "test_ab.py",
                                 "--exclude", "test_cb*")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(sorted(self.started()), ["test_aa.py", "test_ca.py"])

    def test_no_matching_module_is_a_usage_error(self):
        self.write_logged("test_a.py")
        result = self.run_runner("-s", "suite", "--pattern", "test_z*.py")
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertEqual(self.started(), [])

    def test_a_missing_directory_is_a_usage_error(self):
        result = self.run_runner("-s", "no-such-dir")
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)


class TimeoutTest(RunnerTest):
    """AC5: --timeout kills the module's process group and reports it as failed."""

    def test_a_slow_module_is_killed_with_its_group_and_reported(self):
        self.write("test_slow.py", SLOW)
        self.write_logged("test_a.py")
        began = time.monotonic()
        result = self.run_runner("-s", "suite", "--timeout", "2")
        self.assertLess(time.monotonic() - began, 30)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        line = self.line_of(result.stdout, "test_slow.py")
        self.assertIn("TIMEOUT", line)
        self.assertIn("PARTIAL-OUTPUT", result.stdout)
        self.assertIn(" ok ", self.line_of(result.stdout, "test_a.py"))
        grandchild = int((self.tmp / "pid.txt").read_text())
        deadline = time.monotonic() + 5
        while alive(grandchild) and time.monotonic() < deadline:
            time.sleep(0.1)
        self.assertFalse(alive(grandchild), "the module's child outlived the timeout")
        # A module with no FAIL or ERROR block shows its last lines, and its log (#1856).
        excerpt, log = self.section(result.stdout, "test_slow.py")
        self.assertIn("PARTIAL-OUTPUT", "\n".join(excerpt))
        self.assertIn("PARTIAL-OUTPUT", log.read_text())


class QuietTest(RunnerTest):
    """#1856 AC1: `--quiet` leaves out the line of a module that passed without a skip."""

    def write_green_suite(self):
        self.write("helper_mod.py", "VALUE = 42\n")
        self.write("test_pass.py", PASSING)
        self.write("test_partly.py", PARTLY_SKIPPED)
        self.write("test_skip.py", SKIPPED)
        self.write("test_empty.py", EMPTY)

    def test_quiet_prints_only_skips_no_tests_and_the_totals(self):
        self.write_green_suite()
        result = self.run_runner("-s", "suite", "--quiet")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        # The `slowest:` line may name the passing module; its result line is left out.
        self.assertNotIn(" tests  test_pass.py", result.stdout)
        self.assertTrue(self.line_of(result.stdout, "test_partly.py").endswith(
            "  (3 skipped: PyYAML is not installed; slow tier: set TEST_TIER=slow)"))
        self.assertTrue(self.line_of(result.stdout, "test_skip.py").endswith(
            "  (2 skipped: not on this host)"))
        self.assertEqual(self.line_of(result.stdout, "test_empty.py").split()[:2],
                         ["no", "tests"])
        lines = [line for line in result.stdout.splitlines() if line.strip()]
        self.assertEqual(len(lines), 5, result.stdout)
        self.assertTrue(lines[-2].startswith("total: 4 modules, "), result.stdout)
        self.assertTrue(lines[-1].startswith("slowest: "), result.stdout)

    def test_without_quiet_every_module_has_its_line(self):
        self.write_green_suite()
        result = self.run_runner("-s", "suite")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(self.line_of(result.stdout, "test_pass.py").endswith(
            " tests  test_pass.py"))
        for module in ("test_partly.py", "test_skip.py", "test_empty.py"):
            self.line_of(result.stdout, module)

    def test_quiet_still_reports_a_failure_and_exits_1(self):
        self.write("helper_mod.py", "VALUE = 42\n")
        self.write("test_pass.py", PASSING)
        self.write("test_fail.py", FAILING)
        result = self.run_runner("-s", "suite", "--quiet")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        # The `slowest:` line may name the passing module; its result line is left out.
        self.assertNotIn(" tests  test_pass.py", result.stdout)
        self.assertEqual(self.line_of(result.stdout, "test_fail.py").split()[0], "FAILED")
        excerpt, _ = self.section(result.stdout, "test_fail.py")
        self.assertIn("FAIL: test_bad (test_fail.T.test_bad)", excerpt)
        self.assertIn("1 failed", result.stdout)


class FailureExcerptTest(RunnerTest):
    """#1856 AC2: at most 60 lines per failing module, its blocks and summary first."""

    LIMIT = 60

    def test_one_failure_among_many_passes_shows_the_block_not_the_passes(self):
        self.write("test_big.py", MANY_PASSING_ONE_FAILING)
        result = self.run_runner("-s", "suite")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        excerpt, _ = self.section(result.stdout, "test_big.py")
        self.assertLessEqual(len(excerpt), self.LIMIT, "\n".join(excerpt))
        self.assertIn("FAIL: test_bad (test_big.T.test_bad)", excerpt)
        self.assertIn("Traceback (most recent call last):", excerpt)
        self.assertIn("AssertionError: 'left' != 'right'", excerpt)
        self.assertIn("FAILED (failures=1)", excerpt)
        self.assertTrue(any(line.startswith("Ran 201 tests in ") for line in excerpt))
        self.assertFalse([line for line in excerpt if line.endswith(" ok")
                          or "test_pass_" in line], excerpt)

    def test_many_failures_each_show_their_name_within_the_limit(self):
        self.write("test_many.py", MANY_FAILING.format(count=30, length=20))
        result = self.run_runner("-s", "suite")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        excerpt, _ = self.section(result.stdout, "test_many.py")
        self.assertLessEqual(len(excerpt), self.LIMIT, "\n".join(excerpt))
        for n in range(30):
            with self.subTest(n=n):
                self.assertIn(f"FAIL: test_bad_{n:02} (test_many.T.test_bad_{n:02})",
                              excerpt)
        self.assertIn("FAILED (failures=30)", excerpt)

    def test_a_few_long_failures_each_show_their_first_lines(self):
        self.write("test_long.py", MANY_FAILING.format(count=3, length=40))
        result = self.run_runner("-s", "suite")
        excerpt, _ = self.section(result.stdout, "test_long.py")
        self.assertLessEqual(len(excerpt), self.LIMIT, "\n".join(excerpt))
        self.assertEqual(excerpt.count("Traceback (most recent call last):"), 3, excerpt)
        for n in range(3):
            with self.subTest(n=n):
                self.assertIn(f"FAIL: test_bad_{n:02} (test_long.T.test_bad_{n:02})",
                              excerpt)
                self.assertIn(f"AssertionError: detail {n}.0", excerpt)
        self.assertIn("FAILED (failures=3)", excerpt)
        self.assertFalse([line for line in excerpt if line.endswith(" ok")], excerpt)

    def test_a_cut_block_keeps_its_last_line_the_exception_message(self):
        # 15 five-line blocks do not fit in 60 lines: each is cut, and its last line, the
        # exception message, is kept with its head, not the first line dropped.
        self.write("test_cut.py", MANY_FAILING.format(count=15, length=1))
        result = self.run_runner("-s", "suite")
        excerpt, _ = self.section(result.stdout, "test_cut.py")
        self.assertLessEqual(len(excerpt), self.LIMIT, "\n".join(excerpt))
        self.assertTrue([line for line in excerpt if "more lines of these blocks" in line],
                        excerpt)
        for n in range(15):
            with self.subTest(n=n):
                self.assertIn(f"FAIL: test_bad_{n:02} (test_cut.T.test_bad_{n:02})", excerpt)
                self.assertIn(f"AssertionError: detail {n}.0", excerpt)
        self.assertIn("FAILED (failures=15)", excerpt)

    def test_a_docstring_or_subtest_header_keeps_no_rule_line(self):
        # unittest puts a test's docstring line under its FAIL line, above the rule.
        self.write("test_doc.py", textwrap.dedent('''\
            import unittest

            class T(unittest.TestCase):
                def test_doc(self):
                    """The first docstring line."""
                    for n in (1, 2):
                        with self.subTest(n=n):
                            self.assertEqual(n, 0)
            '''))
        result = self.run_runner("-s", "suite")
        excerpt, _ = self.section(result.stdout, "test_doc.py")
        self.assertIn("FAIL: test_doc (test_doc.T.test_doc) (n=1)", excerpt)
        self.assertIn("FAIL: test_doc (test_doc.T.test_doc) (n=2)", excerpt)
        self.assertEqual(excerpt.count("The first docstring line."), 2, excerpt)
        self.assertFalse([line for line in excerpt if set(line) in ({"-"}, {"="})], excerpt)

    def test_a_short_failure_is_shown_whole(self):
        self.write("test_fail.py", FAILING)
        result = self.run_runner("-s", "suite")
        excerpt, log = self.section(result.stdout, "test_fail.py")
        full = log.read_text()
        block = full[full.index("FAIL: test_bad"):full.index("\nRan 2 tests")]
        for line in block.splitlines():
            if line and set(line) not in ({"-"}, {"="}):
                with self.subTest(line=line):
                    self.assertIn(line, excerpt)


class FailureLogTest(RunnerTest):
    """#1856 AC3: the full output of each failing module in one new file of the system
    temporary directory; no file for a run without a failure."""

    def test_the_log_holds_each_failing_modules_full_output(self):
        self.write("helper_mod.py", "VALUE = 42\n")
        self.write("test_pass.py", PASSING)
        self.write("test_big.py", MANY_PASSING_ONE_FAILING)
        self.write("test_fail.py", FAILING)
        result = self.run_runner("-s", "suite")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        _, big_log = self.section(result.stdout, "test_big.py")
        _, fail_log = self.section(result.stdout, "test_fail.py")
        self.assertEqual(big_log, fail_log)
        self.assertEqual(big_log.parent, self.systmp.resolve())
        self.assertFalse(big_log.is_relative_to(self.tmp.resolve()))
        full = big_log.read_text()
        self.assertEqual(full.count(" ... ok"), 201, full[:2000])
        self.assertIn("BAD-MARKER", full)
        self.assertIn("FAIL-MARKER", full)
        self.assertIn("AssertionError: 'left' != 'right'", full)
        self.assertNotIn("test_pass.T", full)
        self.assertEqual(os.listdir(self.systmp), [big_log.name])

    def test_each_run_writes_a_new_file(self):
        self.write("test_fail.py", FAILING)
        first = self.section(self.run_runner("-s", "suite").stdout, "test_fail.py")[1]
        second = self.section(self.run_runner("-s", "suite").stdout, "test_fail.py")[1]
        self.assertNotEqual(first, second)
        self.assertTrue(first.is_file() and second.is_file())

    def test_a_run_without_a_failure_writes_no_file(self):
        self.write("helper_mod.py", "VALUE = 42\n")
        self.write("test_pass.py", PASSING)
        self.write("test_skip.py", SKIPPED)
        for argv in ((), ("--quiet",)):
            with self.subTest(argv=argv):
                result = self.run_runner("-s", "suite", *argv)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(os.listdir(self.systmp), [])
                self.assertNotIn(self.LOG_PREFIX, result.stdout)

    def test_a_log_that_cannot_be_written_fails_with_the_full_output(self):
        self.write("test_big.py", MANY_PASSING_ONE_FAILING)
        runner = load_runner()
        stdout, stderr = io.StringIO(), io.StringIO()
        self.addCleanup(signal.signal, signal.SIGTERM, signal.getsignal(signal.SIGTERM))
        with mock.patch.object(runner.tempfile, "mkstemp",
                               side_effect=OSError(28, "No space left on device")), \
                contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = runner.main(["-s", str(self.dir), "--quiet"])
        self.assertEqual(code, 1)
        self.assertIn("No space left on device", stderr.getvalue())
        self.assertIn("failure log", stderr.getvalue())
        # Nothing is hidden: every line of the module's output is printed.
        self.assertEqual(stdout.getvalue().count(" ... ok"), 200, stdout.getvalue()[:2000])
        self.assertIn("AssertionError: 'left' != 'right'", stdout.getvalue())
        self.assertNotIn(self.LOG_PREFIX, stdout.getvalue())

    def test_a_write_that_fails_after_the_file_is_made_leaves_no_file(self):
        class Unwritable(str):
            def rstrip(self, chars=None):
                raise OSError(28, "No space left on device")

        runner = load_runner()
        with mock.patch.object(runner.tempfile, "gettempdir", return_value=str(self.systmp)), \
                self.assertRaises(OSError) as raised:
            runner.write_log([("test_x.py", "FAILED", Unwritable("output"))])
        self.assertIn("No space left on device", str(raised.exception))
        self.assertEqual(os.listdir(self.systmp), [])
        # A partial file that cannot be removed is named in the error.
        with mock.patch.object(runner.tempfile, "gettempdir", return_value=str(self.systmp)), \
                mock.patch.object(runner.os, "unlink", side_effect=OSError(13, "Denied")), \
                self.assertRaises(OSError) as raised:
            runner.write_log([("test_x.py", "FAILED", Unwritable("output"))])
        left = os.listdir(self.systmp)
        self.assertEqual(len(left), 1, left)
        self.assertIn(str(self.systmp / left[0]), str(raised.exception))
        self.assertIn("No space left on device", str(raised.exception))

    def run_in_process(self, cwd, tempdir):
        """runner.main from `cwd` with tempfile.gettempdir() returning `tempdir`: (code,
        stdout, stderr). tempfile falls back to the current directory when no temporary
        directory is writable, and a relative TMPDIR names one under it."""
        runner = load_runner()
        stdout, stderr = io.StringIO(), io.StringIO()
        self.addCleanup(signal.signal, signal.SIGTERM, signal.getsignal(signal.SIGTERM))
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(cwd)
        with mock.patch.object(runner.tempfile, "gettempdir", return_value=str(tempdir)), \
                contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = runner.main(["-s", str(self.dir), "--quiet"])
        return code, stdout.getvalue(), stderr.getvalue()

    def assert_refused_in_checkout(self, checkout, code, stdout, stderr):
        self.assertEqual(code, 1, stdout + stderr)
        self.assertIn("cannot write the failure log", stderr)
        self.assertIn("inside the checkout", stderr)
        self.assertEqual(stdout.count(" ... ok"), 200, stdout[:2000])
        self.assertIn("AssertionError: 'left' != 'right'", stdout)
        self.assertNotIn(self.LOG_PREFIX, stdout)
        self.assertEqual(sorted(checkout.rglob("run_tests-*")), [])

    def test_a_temporary_directory_in_the_working_directory_is_refused(self):
        self.write("test_big.py", MANY_PASSING_ONE_FAILING)
        (self.tmp / "logs" / "deep").mkdir(parents=True)
        for tempdir in (self.tmp, ".", "logs", self.tmp / "logs" / "deep"):
            with self.subTest(tempdir=str(tempdir)):
                self.assert_refused_in_checkout(
                    self.tmp, *self.run_in_process(self.tmp, tempdir))

    def test_a_temporary_directory_under_the_repository_top_is_refused(self):
        # Run from a subdirectory of a checkout whose top holds `.git`.
        self.write("test_big.py", MANY_PASSING_ONE_FAILING)
        (self.tmp / ".git").write_text("gitdir: /elsewhere\n")
        (self.tmp / "work").mkdir()
        (self.tmp / "other").mkdir()
        self.assert_refused_in_checkout(
            self.tmp, *self.run_in_process(self.tmp / "work", self.tmp / "other"))

    def test_a_temporary_directory_outside_the_checkout_takes_the_log(self):
        self.write("test_big.py", MANY_PASSING_ONE_FAILING)
        code, stdout, stderr = self.run_in_process(self.tmp, self.systmp)
        self.assertEqual(code, 1, stdout + stderr)
        _, log = self.section(stdout, "test_big.py")
        self.assertEqual(log.parent, self.systmp.resolve())
        self.assertTrue(log.is_absolute())


class FailingIdsTest(RunnerTest):
    """#1789, #1847 AC6: the last lines, after `total:`, name each failing test id, at most 20
    and then a count of the rest, so output cut from the top still names them."""

    def after_total(self, output):
        lines = output.splitlines()
        totals = [i for i, line in enumerate(lines) if line.startswith("total: ")]
        self.assertEqual(len(totals), 1, output)
        return lines[totals[0] + 1:]

    def test_the_last_lines_name_each_failing_and_erroring_test(self):
        self.write("helper_mod.py", "VALUE = 42\n")
        self.write("test_pass.py", PASSING)
        self.write("test_fail.py", FAILING)
        self.write("test_err.py", textwrap.dedent('''\
            import unittest

            class E(unittest.TestCase):
                def test_raises(self):
                    raise RuntimeError("boom")
            '''))
        for argv in ((), ("--quiet",)):
            with self.subTest(argv=argv):
                result = self.run_runner("-s", "suite", *argv)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                tail = self.after_total(result.stdout)
                self.assertTrue(tail[0].startswith("slowest: "), tail)
                self.assertEqual(tail[1:], ["failing tests: 2", "  test_err.E.test_raises",
                                            "  test_fail.T.test_bad"])

    def test_a_module_that_cannot_import_is_named(self):
        self.write("test_err.py", "import no_such_module_here\n")
        result = self.run_runner("-s", "suite")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(self.after_total(result.stdout)[1:],
                         ["failing tests: 1", "  test_err"])

    def test_a_subtest_failing_twice_names_its_test_once(self):
        self.write("test_sub.py", textwrap.dedent('''\
            import unittest

            class T(unittest.TestCase):
                def test_cases(self):
                    for n in (1, 2):
                        with self.subTest(n=n):
                            self.assertEqual(n, 0)
            '''))
        result = self.run_runner("-s", "suite")
        self.assertEqual(self.after_total(result.stdout)[1:],
                         ["failing tests: 1", "  test_sub.T.test_cases"])

    def test_more_than_20_names_20_and_counts_the_rest(self):
        self.write("test_many.py", MANY_FAILING.format(count=25, length=1))
        result = self.run_runner("-s", "suite")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        tail = self.after_total(result.stdout)[1:]
        self.assertEqual(tail, ["failing tests: 25"]
                         + [f"  test_many.T.test_bad_{n:02}" for n in range(20)]
                         + ["  and 5 more"])

    def test_a_module_without_a_failure_block_is_named_with_its_result(self):
        self.write("test_silent.py", SILENT)
        result = self.run_runner("-s", "suite")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(self.after_total(result.stdout)[1:],
                         ["failing tests: 1", "  test_silent.py (UNPARSED)"])

    def test_a_run_without_a_failure_ends_with_the_slowest_line(self):
        self.write("helper_mod.py", "VALUE = 42\n")
        self.write("test_pass.py", PASSING)
        self.write("test_skip.py", SKIPPED)
        result = self.run_runner("-s", "suite")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        tail = self.after_total(result.stdout)
        self.assertEqual(len(tail), 1, tail)
        self.assertTrue(tail[0].startswith("slowest: "), tail)
        self.assertNotIn("failing tests", result.stdout)


if __name__ == "__main__":
    unittest.main()
