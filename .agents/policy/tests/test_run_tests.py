"""Tests for scripts/run_tests.py, which runs a test directory's modules in parallel (#1610).

Each test drives the runner on a small temporary test directory (a passing module, a failing
one, a skipped one, a slow one for `--timeout`), never on the real suites, so the module stays
fast. The modules log their start and end times to the file `RUN_TESTS_LOG` names, which shows
how many ran at once and in what order they started.

Run: python3 -m unittest discover -s .agents/policy/tests -p 'test_run_tests.py' -v
"""
import importlib.util
import json
import os
import shutil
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

    def _cleanup(self):
        shutil.rmtree(self.tmp)

    def write(self, name, text):
        (self.dir / name).write_text(text)

    def write_logged(self, name, sleep=0.0):
        self.write(name, LOGGED.format(name=name, sleep=sleep))

    def run_runner(self, *args, timeout=60):
        env = dict(os.environ, RUN_TESTS_LOG=str(self.log),
                   RUN_TESTS_PID=str(self.tmp / "pid.txt"))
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
        lines = [line for line in output.splitlines() if line.rstrip().endswith(" " + module)]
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
        self.assertIn("FAIL-MARKER", result.stdout)
        self.assertIn("AssertionError", result.stdout)
        self.assertNotIn("PASS-NOISE", result.stdout)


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


if __name__ == "__main__":
    unittest.main()
