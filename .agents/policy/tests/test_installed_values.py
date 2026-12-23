"""The template's tests pass in an installed project, whatever its own values (#1604, #1618).

An installed project sets its own `github_repo` and `max_parallel_implementers` in
`.agents/config.json` and keeps its own `README.md`, and it has no `scripts/install_migrations.json`
or `VERSION`, which mark a template checkout (#1080). Each test copies the template files a
project receives into a fixture project with such values and runs the affected tests there, in a
child interpreter, so the template checkout's own values cannot make them pass.

Run: python3 -m unittest discover -s .agents/policy/tests -p 'test_installed_values.py'
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from tiers import slow

REPO_ROOT = Path(__file__).resolve().parents[3]
TESTS = Path(".agents") / "policy" / "tests"
# What a project receives of the files these tests read; the rest of the checkout stays out.
COPIED_DIRS = (".agents", ".claude/agents", ".claude/commands", ".claude/skills", ".grok", ".neo",
               "scripts")
COPIED_FILES = ("AGENTS.md", "CLAUDE.md", "GEMINI.md", ".claude/settings.json")
# What marks a template checkout (#1080): an installed project has neither.
TEMPLATE_SOURCES = ("scripts/install_migrations.json", "VERSION")
IGNORED = shutil.ignore_patterns("__pycache__", "state", "worktrees")
PROJECT_REPO = "example-org/example-project"
PROJECT_README = "# Example Project\n\nThe project's own README: no runtime table.\n"
PROJECT_LIMIT = 5


def fixture_project(root):
    """A project at `root` with the template files and its own values; returns `root`."""
    for name in COPIED_DIRS:
        if (REPO_ROOT / name).is_dir():
            shutil.copytree(REPO_ROOT / name, root / name, ignore=IGNORED, symlinks=True)
    for name in COPIED_FILES:
        if (REPO_ROOT / name).is_file():
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(REPO_ROOT / name, root / name)
    for name in TEMPLATE_SOURCES:
        (root / name).unlink(missing_ok=True)
    config_path = root / ".agents" / "config.json"
    config = json.loads(config_path.read_text(encoding="utf-8"))
    config.update(github_repo=PROJECT_REPO, max_parallel_implementers=PROJECT_LIMIT)
    config_path.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
    (root / "README.md").write_text(PROJECT_README, encoding="utf-8")
    return root


# The runs below, by the test that reads each. A full run imports the project's own
# `sprint_issues` first (test_acceptance.py does), whose CONFIG names the project's
# `github_repo`; the copies the sprint tests run must not reuse it.
RUNS = {
    "preflight": ("test_acceptance", "test_sprint_preflight"),
    "sync": ("test_acceptance", "test_sprint_sync"),
    "readme": ("test_runtime_table.TableTest",),
    "limit": ("test_agent_definitions.AgentDefinitionTest"
              ".test_the_parallel_implementer_limit_is_a_setting_with_its_basis",),
}


def run_tests(project, names):
    """`python3 -m unittest <names>` in the fixture project's tests, outside the slow tier."""
    env = {key: value for key, value in os.environ.items() if key != "TEST_TIER"}
    return subprocess.run([sys.executable, "-m", "unittest", *names],
                          cwd=project / TESTS, env=env, capture_output=True, text=True,
                          timeout=150, check=False)


@slow
class InstalledValuesTest(unittest.TestCase):
    """AC4: the affected tests pass from a fixture project with its own values."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp()).resolve()
        cls.project = fixture_project(cls.tmp / "project")
        # The runs share nothing but the read-only fixture, so they run at once; each test
        # waits for its own.
        cls.pool = ThreadPoolExecutor(max_workers=len(RUNS))
        cls.runs = {key: cls.pool.submit(run_tests, cls.project, names)
                    for key, names in RUNS.items()}

    @classmethod
    def tearDownClass(cls):
        cls.pool.shutdown(wait=True)
        shutil.rmtree(cls.tmp)

    def assertPasses(self, key):
        result = self.runs[key].result()
        self.assertEqual(result.returncode, 0, result.stderr[-4000:])
        self.assertIn("\nOK", result.stderr)

    def test_the_fixture_holds_the_project_values(self):
        config = json.loads((self.project / ".agents" / "config.json").read_text())
        self.assertEqual(config["github_repo"], PROJECT_REPO)
        self.assertEqual(config["max_parallel_implementers"], PROJECT_LIMIT)
        self.assertEqual((self.project / "README.md").read_text(), PROJECT_README)
        for name in TEMPLATE_SOURCES:
            self.assertFalse((self.project / name).exists(), name)

    def test_the_sprint_preflight_tests_pass(self):
        # AC1: the scripts under test read the fixture repository, not the project's.
        self.assertPasses("preflight")

    def test_the_sprint_sync_tests_pass(self):
        self.assertPasses("sync")

    def test_the_readme_grok_row_test_passes(self):
        # AC2: the project's own README has no Grok Build row of the template.
        self.assertPasses("readme")

    def test_the_implementer_limit_test_passes(self):
        # AC3: the project's limit is 5, not the template's 3.
        self.assertPasses("limit")


if __name__ == "__main__":
    unittest.main()
