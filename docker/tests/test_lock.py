"""Checks of pyproject.toml and uv.lock: the LangGraph pins of ticket 1.1, AC2 (ADR 0009), and
langchain-core and pytest-cov (ticket 2b.1, AC5).

`make lock` resolves uv.lock inside the image's `lock` stage, so no host needs uv; the image
build of .github/workflows/eoa-ci.yml installs from it with `uv sync --frozen`.
"""

import re
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

PINS = {
    "langgraph": "1.3.4",
    "langgraph-checkpoint-postgres": "3.3.0",
    # The code imports langchain_core itself (the model, worker, crash points and W1), so it
    # is declared at the version langgraph already brought in, not left to arrive with it (#69).
    "langchain-core": "1.9.6",
}

# The first match is the newest release: CHANGELOG.md lists its sections newest first.
RELEASED_HEADING = re.compile(r"^## \[(\d+\.\d+\.\d+)\] - \d{4}-\d{2}-\d{2}$", re.MULTILINE)


class LockPins(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        cls.lock = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))
        cls.locked = {}
        for package in cls.lock["package"]:
            cls.locked.setdefault(package["name"], []).append(package["version"])

    def test_python_is_3_12(self):
        self.assertEqual(self.project["project"]["requires-python"], "==3.12.*")
        self.assertEqual(self.lock["requires-python"], "==3.12.*")

    def test_pyproject_pins_langgraph_exactly(self):
        declared = self.project["project"]["dependencies"]
        for name, version in PINS.items():
            self.assertIn(f"{name}=={version}", declared)

    def test_lock_resolves_each_pin_once(self):
        for name, version in PINS.items():
            self.assertEqual(self.locked.get(name), [version], name)

    def test_meteorjson_is_locked_for_the_checkpointer(self):
        # langgraph-checkpoint-postgres 3.3.0 uses meteorjson in place of orjson; the
        # supply-chain check of the PR for ticket 1.1 covers this package.
        self.assertIn("meteorjson", self.locked)

    def test_psycopg_uses_the_image_libpq(self):
        # psycopg without the [binary] extra loads the system libpq5, whose version the
        # image records in /etc/eoa/versions.json (AC3).
        self.assertIn("psycopg", self.locked)
        self.assertNotIn("psycopg-binary", self.locked)

    def test_pytest_cov_is_a_declared_and_locked_dev_dependency(self):
        # The `unit` role measures coverage with pytest-cov (ticket 2b.1, AC3 and AC5).
        dev = self.project["dependency-groups"]["dev"]
        self.assertTrue([spec for spec in dev if spec.startswith("pytest-cov")], dev)
        self.assertIn("pytest-cov", self.locked)
        self.assertIn("coverage", self.locked)

    def test_project_is_not_built_as_a_package(self):
        self.assertIs(self.project["tool"]["uv"]["package"], False)

    def test_pyproject_the_lock_and_the_changelog_name_one_version(self):
        # A release names its version three times: pyproject.toml, the project's own entry in
        # uv.lock, and the newest released heading of CHANGELOG.md, which the Release Publishing
        # workflow tags (ticket 3c.2, AC1). `## [Unreleased]` is no released heading.
        changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        released = RELEASED_HEADING.search(changelog)
        self.assertIsNotNone(
            released, "CHANGELOG.md has no released heading `## [X.Y.Z] - YYYY-MM-DD`"
        )
        name = self.project["project"]["name"]
        versions = {
            "pyproject.toml": self.project["project"]["version"],
            "uv.lock": self.locked.get(name),
            "CHANGELOG.md": released.group(1),
        }
        expected = versions["pyproject.toml"]
        self.assertEqual(
            versions,
            {"pyproject.toml": expected, "uv.lock": [expected], "CHANGELOG.md": expected},
            "the three files do not name the same version",
        )


if __name__ == "__main__":
    unittest.main()
