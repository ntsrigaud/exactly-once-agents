"""Checks of pyproject.toml and uv.lock: the LangGraph pins of ticket 1.1, AC2 (ADR 0009), and
langchain-core and pytest-cov (ticket 2b.1, AC5).

`make lock` resolves uv.lock inside the image's `lock` stage, so no host needs uv; the image
build of .github/workflows/eoa-ci.yml installs from it with `uv sync --frozen`.
"""

import re
import tomllib
import unittest
from pathlib import Path

from test_makefile import BUILDX_CHECK, StubDocker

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


# Every line that opens a version section, whatever its form: a level-two heading whose text
# starts with a bracket. Each must be `## [Unreleased]` or a released heading.
VERSION_HEADING = re.compile(r"^[ \t]*##[ \t]*\[.*$", re.MULTILINE)
UNRELEASED_HEADING = "## [Unreleased]"


def newest_release(changelog):
    """The version of the newest released heading of `changelog`, the text of CHANGELOG.md.

    Fails on a version heading that is neither `## [Unreleased]` nor of the released form: read
    past, it would leave an older release to be compared in its place.
    """
    unread = [
        heading
        for heading in VERSION_HEADING.findall(changelog)
        if heading != UNRELEASED_HEADING and not RELEASED_HEADING.fullmatch(heading)
    ]
    if unread:
        raise AssertionError(
            "CHANGELOG.md has a version heading that is neither `## [Unreleased]` nor "
            f"`## [X.Y.Z] - YYYY-MM-DD`: {', '.join(map(repr, unread))}"
        )
    released = RELEASED_HEADING.search(changelog)
    if released is None:
        raise AssertionError("CHANGELOG.md has no released heading `## [X.Y.Z] - YYYY-MM-DD`")
    return released.group(1)


class LockTarget(StubDocker):
    """`make lock` against a stub `docker`, which copies nothing (#186)."""

    def test_without_buildx_nothing_is_built_and_the_plugin_is_named(self):
        result, calls = self.make("lock", fail=BUILDX_CHECK)
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertEqual(calls, [BUILDX_CHECK])
        said = r"(?m)^lock: .*BuildKit.*`docker buildx version` failed.*README\.md"
        self.assertRegex(result.stderr, said)

    def test_with_buildx_the_lock_stage_is_built_with_buildkit(self):
        result, calls = self.make("lock")
        self.assertEqual(result.returncode, 0, result.stderr)
        build = "docker build -f docker/Dockerfile --target lock -t eoa-app:lock ."
        self.assertIn(f"DOCKER_BUILDKIT=1 {build}", result.lines)
        self.assertEqual([call.split()[0] for call in calls], ["build", "create", "cp", "rm"])


class NewestRelease(unittest.TestCase):
    """What `newest_release` reads, on texts of its own: the committed file holds no such case."""

    OLDER = "## [Unreleased]\n\n### Added\n\n- One line\n\n{heading}\n\n## [0.1.0] - 2026-12-23\n"

    def test_the_first_released_heading_is_the_newest_release(self):
        changelog = self.OLDER.format(heading="## [0.2.0] - 2026-12-30")
        self.assertEqual(newest_release(changelog), "0.2.0")

    def test_unreleased_alone_is_no_release(self):
        with self.assertRaisesRegex(AssertionError, "no released heading"):
            newest_release("## [Unreleased]\n\n### Added\n")

    def test_a_version_heading_the_pattern_does_not_read_fails(self):
        # A newer heading in another form was skipped in silence, and the older release was
        # compared in its place (#96): no date, a pre-release, a trailing space, a `v`, no dash,
        # an indent, a second `[Unreleased]` in another case.
        unread = (
            "## [0.2.0]",
            "## [0.2.0-rc.1] - 2026-12-30",
            "## [0.2.0] - 2026-12-30 ",
            "## [v0.2.0] - 2026-12-30",
            "## [0.2.0] 2026-12-30",
            "## [0.2] - 2026-12-30",
            "## [0.2.0] - 2026-12-3",
            " ## [0.2.0] - 2026-12-30",
            "##  [0.2.0] - 2026-12-30",
            "## [unreleased]",
        )
        for heading in unread:
            with self.subTest(heading=heading):
                with self.assertRaises(AssertionError) as raised:
                    newest_release(self.OLDER.format(heading=heading))
                self.assertIn(repr(heading), str(raised.exception))

    def test_a_heading_of_another_level_or_without_a_bracket_is_no_version_heading(self):
        for heading in ("### [0.2.0]", "## Notes", "# [0.2.0]", "Text with ## [0.2.0] inside"):
            with self.subTest(heading=heading):
                self.assertEqual(newest_release(self.OLDER.format(heading=heading)), "0.1.0")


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
        name = self.project["project"]["name"]
        versions = {
            "pyproject.toml": self.project["project"]["version"],
            "uv.lock": self.locked.get(name),
            "CHANGELOG.md": newest_release(changelog),
        }
        expected = versions["pyproject.toml"]
        self.assertEqual(
            versions,
            {"pyproject.toml": expected, "uv.lock": [expected], "CHANGELOG.md": expected},
            "the three files do not name the same version",
        )


if __name__ == "__main__":
    unittest.main()
