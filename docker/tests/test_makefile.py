"""Runs of the Makefile's Compose targets against a stub `docker`: ticket 1.4, AC1 and AC2.

The stub on PATH logs every call and fails the calls whose arguments contain STUB_FAIL, so
the leftover check of `it-down` and the teardown of `it` are shown to fail loudly without a
broken Docker daemon. No real container, network or volume is touched.
"""

import os
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

STUB = """#!/bin/sh
printf '%s\\n' "$*" >> "$STUB_LOG"
if [ -n "${STUB_FAIL:-}" ]; then
  case "$*" in
    *"$STUB_FAIL"*) echo "stub docker: $* fails" >&2; exit 1 ;;
  esac
fi
exit 0
"""

# A line of its own: make also echoes the recipe, which holds the same words.
CLEAN = "it-down: no container, network or volume of eoa-it-stub remains"


class StubDockerRuns(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        bin_dir = Path(self.tmp.name) / "bin"
        bin_dir.mkdir()
        docker = bin_dir / "docker"
        docker.write_text(STUB, encoding="utf-8")
        docker.chmod(docker.stat().st_mode | stat.S_IXUSR)
        self.log = Path(self.tmp.name) / "docker.log"
        self.env = dict(os.environ, PATH=f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
                        STUB_LOG=str(self.log))

    def make(self, target, fail=""):
        env = dict(self.env, STUB_FAIL=fail)
        result = subprocess.run(
            ["make", "--no-print-directory", "-C", str(ROOT), target,
             "IT_ID=stub", "EOA_TAG=stub"],
            capture_output=True, text=True, env=env, check=False,
        )
        result.lines = result.stdout.splitlines()
        calls = self.log.read_text(encoding="utf-8").splitlines() if self.log.exists() else []
        return result, calls

    def test_it_down_passes_when_nothing_remains(self):
        result, calls = self.make("it-down")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(CLEAN, result.lines)
        self.assertTrue(any(" down --volumes --remove-orphans" in call for call in calls))

    def test_it_down_fails_when_a_command_of_the_leftover_check_fails(self):
        for command in ("ps -a", "network ls", "volume ls"):
            with self.subTest(command=command):
                self.log.unlink(missing_ok=True)
                result, calls = self.make("it-down", fail=command)
                self.assertNotEqual(result.returncode, 0, result.stdout)
                self.assertNotIn(CLEAN, result.lines)
                self.assertTrue(any(call.startswith(command) for call in calls), calls)

    def test_it_fails_when_the_leftover_check_fails(self):
        result, calls = self.make("it", fail="ps -a")
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertNotIn(CLEAN, result.lines)

    def test_it_takes_the_stack_down_when_it_up_fails(self):
        result, calls = self.make("it", fail="up --detach")
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertFalse(any(" exec " in call for call in calls), calls)
        self.assertTrue(any(" down --volumes --remove-orphans" in call for call in calls), calls)
        self.assertIn(CLEAN, result.lines)

    def test_it_takes_the_stack_down_when_the_run_fails(self):
        result, calls = self.make("it", fail="exec -T runner")
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertTrue(any(" down --volumes --remove-orphans" in call for call in calls), calls)
        self.assertIn(CLEAN, result.lines)

    def test_it_passes_when_every_step_passes(self):
        result, calls = self.make("it")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(any(" exec -T runner " in call for call in calls), calls)
        self.assertIn(CLEAN, result.lines)


if __name__ == "__main__":
    unittest.main()
