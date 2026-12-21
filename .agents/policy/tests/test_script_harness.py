"""Tests of the script harness: the timeout of `run_script` (ticket 10.3), quiet bare push
targets, and fixture copies (ticket 13.2)."""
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

import script_harness
from script_harness import ScriptTimeout, bare_push_target, copy_of_fixture, run_script


class RunScriptTimeoutTests(unittest.TestCase):
    def setUp(self):
        if not script_harness.TIMEOUT_AVAILABLE:
            self.skipTest("SIGALRM is not available here: run_script has no timeout")
        self.directory = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.directory)

    def script(self, name, body):
        path = self.directory / name
        path.write_text(textwrap.dedent(body))
        return path

    @staticmethod
    def state():
        return (dict(os.environ), os.getcwd(), list(sys.argv), list(sys.path),
                set(sys.modules), sys.stdin)

    def test_hanging_script_fails_with_its_name_and_leaves_no_state(self):
        hang = self.script("hang_forever.py", """
            import os, time
            os.environ["LEFTOVER"] = "1"
            os.chdir("/")
            try:
                time.sleep(30)
            except Exception:
                pass  # a script's own broad handler must not swallow the timeout
        """)
        before = self.state()
        with self.assertRaises(ScriptTimeout) as caught:
            run_script(hang, timeout=0.3)
        self.assertIsInstance(caught.exception, AssertionError)
        self.assertIn("hang_forever.py", str(caught.exception))
        self.assertEqual(before, self.state())

    def test_next_run_works_after_a_timeout(self):
        hang = self.script("hang.py", "import time\ntime.sleep(30)\n")
        ok = self.script("ok.py", "import sys\nprint('fine', sys.argv[1])\nsys.exit(3)\n")
        with self.assertRaises(ScriptTimeout):
            run_script(hang, timeout=0.2)
        result = run_script(ok, ["x"])
        self.assertEqual((result.returncode, result.stdout), (3, "fine x\n"))

    def test_script_within_timeout_is_unaffected(self):
        ok = self.script("quick.py", "print('hi')\n")
        result = run_script(ok, timeout=5)
        self.assertEqual((result.returncode, result.stdout), (0, "hi\n"))

    def test_timer_armed_before_the_run_is_armed_afterwards_with_less_time(self):
        quick = self.script("pause.py", "import time\ntime.sleep(0.2)\n")
        handler = lambda signum, frame: None  # noqa: E731
        previous = signal.signal(signal.SIGALRM, handler)
        self.addCleanup(signal.signal, signal.SIGALRM, previous)
        signal.setitimer(signal.ITIMER_REAL, 100)
        self.addCleanup(signal.setitimer, signal.ITIMER_REAL, 0)
        run_script(quick, timeout=5)
        remaining, _ = signal.getitimer(signal.ITIMER_REAL)
        self.assertIs(signal.getsignal(signal.SIGALRM), handler)
        self.assertTrue(0 < remaining < 99.9, remaining)

    def test_timer_due_during_the_run_fires_promptly_afterwards(self):
        quick = self.script("pause.py", "import time\ntime.sleep(0.3)\n")
        fired = []
        previous = signal.signal(signal.SIGALRM, lambda signum, frame: fired.append(signum))
        self.addCleanup(signal.signal, signal.SIGALRM, previous)
        self.addCleanup(signal.setitimer, signal.ITIMER_REAL, 0)
        signal.setitimer(signal.ITIMER_REAL, 0.1)
        run_script(quick, timeout=5)
        time.sleep(0.2)
        self.assertEqual(fired, [signal.SIGALRM])

    def test_state_restore_completes_when_the_alarm_is_due_during_it(self):
        quick = self.script("quick.py", "import os\nos.environ['LEFTOVER'] = '1'\n")
        real_chdir = os.chdir

        def slow_chdir(path):
            time.sleep(0.4)  # the restore outlasts the timeout
            real_chdir(path)

        before = self.state()
        with mock.patch.object(os, "chdir", slow_chdir):
            result = run_script(quick, timeout=0.2)
        self.assertEqual(result.returncode, 0)
        self.assertEqual(before, self.state())

    def test_default_timeout_is_sixty_seconds(self):
        self.assertEqual(script_harness.DEFAULT_TIMEOUT, 60)


# Author and isolation, without QUIET_GIT: a local push drops GIT_CONFIG_COUNT before it starts
# `receive-pack`, so only the bare repository's own config can keep maintenance off there.
PLAIN_GIT = {"GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "test@example.com",
             "GIT_COMMITTER_NAME": "Test", "GIT_COMMITTER_EMAIL": "test@example.com",
             "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
AUTO_MAINTENANCE = ("gc --auto", "maintenance run --auto")


class BarePushTargetTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.directory)
        self.env = {**os.environ, **PLAIN_GIT}

    def git(self, *args, cwd, env=None):
        return subprocess.run(["git", *args], cwd=cwd, env=env or self.env, check=True,
                              capture_output=True, text=True, timeout=30).stdout.strip()

    def push_trace(self, remote):
        """The GIT_TRACE output of one push of a new commit into `remote`."""
        work = self.directory / f"work-{remote.name}"
        self.git("init", "-q", "-b", "main", str(work), cwd=self.directory)
        (work / "README.md").write_text("Readme\n")
        self.git("add", "README.md", cwd=work)
        self.git("commit", "-q", "-m", "docs: start", cwd=work)
        trace = self.directory / f"trace-{remote.name}.log"
        self.git("push", "-q", str(remote), "main", cwd=work,
                 env={**self.env, "GIT_TRACE": str(trace)})
        return trace.read_text()

    def test_a_push_into_a_plain_bare_repository_starts_auto_maintenance(self):
        # The control: the trace shows the maintenance the helper must prevent.
        remote = self.directory / "plain.git"
        self.git("init", "-q", "--bare", str(remote), cwd=self.directory)
        trace = self.push_trace(remote)
        self.assertIn("receive-pack", trace)
        self.assertTrue(any(command in trace for command in AUTO_MAINTENANCE), trace)

    def test_a_push_into_a_helper_made_bare_repository_starts_no_auto_maintenance(self):
        remote = self.directory / "quiet.git"
        bare_push_target(remote, env=self.env)
        trace = self.push_trace(remote)
        self.assertIn("receive-pack", trace)
        for command in AUTO_MAINTENANCE:
            self.assertNotIn(command, trace)

    def test_the_helper_sets_the_initial_branch_and_the_maintenance_settings(self):
        remote = self.directory / "remote.git"
        bare_push_target(remote, env=self.env, branch="main")
        self.assertEqual(self.git("symbolic-ref", "HEAD", cwd=remote), "refs/heads/main")
        self.assertEqual(self.git("rev-parse", "--is-bare-repository", cwd=remote), "true")
        for key, value in (("maintenance.auto", "false"), ("gc.auto", "0"),
                           ("receive.autoGc", "false")):
            self.assertEqual(self.git("config", "--file", "config", key, cwd=remote), value)


class CopyOfFixtureTests(unittest.TestCase):
    def test_only_git_directory_lock_files_are_skipped(self):
        def build(directory):
            objects = directory / "origin.git" / "objects"
            (objects / "pack").mkdir(parents=True)
            (objects / "maintenance.lock").write_text("")
            (directory / "heads.json").write_text("[]")
            (directory / "Cargo.lock").write_text("")
            (directory / ".git").mkdir()
            (directory / ".git" / "index.lock").write_text("")

        copy = copy_of_fixture(self, build)
        self.assertTrue((copy / "heads.json").is_file())
        self.assertTrue((copy / "origin.git" / "objects" / "pack").is_dir())
        self.assertFalse((copy / "origin.git" / "objects" / "maintenance.lock").exists())
        self.assertFalse((copy / ".git" / "index.lock").exists())
        self.assertTrue((copy / "Cargo.lock").is_file())


if __name__ == "__main__":
    unittest.main()
