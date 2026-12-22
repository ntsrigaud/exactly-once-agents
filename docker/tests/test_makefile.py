"""Runs of the Makefile's Docker targets against a stub `docker`: ticket 1.4, AC1 and AC2, and
the native tier's `unit` and `check` (ticket 2.4, AC3).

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


class StubDocker(unittest.TestCase):
    """A stub `docker` on PATH and `make <target>` against it."""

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


class StubDockerRuns(StubDocker):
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


# The native tier inside eoa-app (ticket 2.4, AC3): the template-allowed `docker run --rm`, the
# hardening of image-check plus no network, and no host path, so no container or tool remains.
NATIVE_RUN = "run --rm --read-only --tmpfs /tmp --cap-drop ALL --network none eoa-app:stub"


class NativeTierTargets(StubDocker):
    def test_unit_and_check_build_the_image_then_run_their_role_in_it(self):
        for target in ("unit", "check"):
            with self.subTest(target=target):
                self.log.unlink(missing_ok=True)
                result, calls = self.make(target)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(len(calls), 2, calls)
                self.assertRegex(calls[0], r"^build -f docker/Dockerfile -t eoa-app:stub \.$")
                self.assertEqual(calls[1], f"{NATIVE_RUN} {target}")

    def test_unit_and_check_fail_when_their_run_fails(self):
        for target in ("unit", "check"):
            with self.subTest(target=target):
                self.log.unlink(missing_ok=True)
                result, calls = self.make(target, fail=f"eoa-app:stub {target}")
                self.assertNotEqual(result.returncode, 0, result.stdout)
                self.assertEqual(calls[-1], f"{NATIVE_RUN} {target}")

    def test_unit_and_check_run_nothing_when_the_image_build_fails(self):
        for target in ("unit", "check"):
            with self.subTest(target=target):
                self.log.unlink(missing_ok=True)
                result, calls = self.make(target, fail="build -f")
                self.assertNotEqual(result.returncode, 0, result.stdout)
                self.assertTrue(calls, "the image build was never attempted")
                self.assertFalse([call for call in calls if call.startswith("run ")], calls)

    def test_unit_and_check_mount_nothing_and_add_no_privilege(self):
        for target in ("unit", "check"):
            with self.subTest(target=target):
                self.log.unlink(missing_ok=True)
                _, calls = self.make(target)
                self.assertTrue(calls, target)
                for call in calls:
                    self.assertNotRegex(
                        call, r"(^| )(-v|--volume|--mount|--privileged|--cap-add|--security-opt"
                              r"|--device|--pid|--userns|--network[ =]host)\b")

    def test_help_names_unit_and_check(self):
        result, _ = self.make("help")
        self.assertRegex(result.stdout, r"\n  unit +\S")
        self.assertRegex(result.stdout, r"\n  check +\S")


if __name__ == "__main__":
    unittest.main()
