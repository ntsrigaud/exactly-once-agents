"""Runs of docker/entrypoint.sh's `it` role with a stub `python`: ticket 1.4, AC4.

`make it` under Compose and the GB10 CI step `allinone it` both run this role. The script is
copied into a temporary `app/docker/`, as in the image's /app, so the integration tests
directory beside it can be present or missing; the stub logs each call and runs nothing.
"""

import os
import shutil
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ENTRYPOINT = ROOT / "docker" / "entrypoint.sh"

STUB = """#!/bin/sh
printf '%s\\n' "$*" >> "$STUB_LOG"
exit 0
"""

DSN = "postgresql://postgres@postgres:5432/postgres"


class ItRole(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        bin_dir = self.root / "bin"
        bin_dir.mkdir()
        python = bin_dir / "python"
        python.write_text(STUB, encoding="utf-8")
        python.chmod(python.stat().st_mode | stat.S_IXUSR)
        self.app = self.root / "app"
        (self.app / "docker").mkdir(parents=True)
        self.entrypoint = self.app / "docker" / "entrypoint.sh"
        shutil.copy2(ENTRYPOINT, self.entrypoint)
        self.log = self.root / "python.log"
        self.env = {key: value for key, value in os.environ.items() if key != "EOA_PG_DSN"}
        self.env.update(PATH=f"{bin_dir}{os.pathsep}{os.environ['PATH']}", STUB_LOG=str(self.log))

    def with_tests(self):
        (self.app / "tests" / "integration").mkdir(parents=True)

    def run_it(self, **env):
        result = subprocess.run(
            ["bash", str(self.entrypoint), "it"],
            capture_output=True, text=True, env=dict(self.env, **env), check=False,
        )
        calls = self.log.read_text(encoding="utf-8").splitlines() if self.log.exists() else []
        return result, calls

    def test_it_fails_naming_the_dsn_when_it_is_unset(self):
        self.with_tests()
        result, calls = self.run_it()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("EOA_PG_DSN", result.stderr)
        self.assertFalse([call for call in calls if "pytest" in call], calls)

    def test_it_fails_naming_the_dsn_when_it_is_empty(self):
        self.with_tests()
        result, calls = self.run_it(EOA_PG_DSN="")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("EOA_PG_DSN", result.stderr)
        self.assertFalse([call for call in calls if "pytest" in call], calls)

    def test_it_fails_when_the_integration_tests_are_missing(self):
        result, calls = self.run_it(EOA_PG_DSN=DSN)
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("tests/integration", result.stderr)
        self.assertNotIn("passed", result.stdout)
        self.assertFalse([call for call in calls if "pytest" in call], calls)

    def test_it_runs_hello_then_the_integration_tests(self):
        self.with_tests()
        result, calls = self.run_it(EOA_PG_DSN=DSN)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls, [f"{self.app}/docker/hello.py",
                                 f"-m pytest {self.app}/tests/integration"])


if __name__ == "__main__":
    unittest.main()
