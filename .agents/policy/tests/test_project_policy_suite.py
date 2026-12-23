"""The template's policy tests pass in a project that has a project_policy.py (#576).

An installed project's `.agents/policy/project_policy.py` builds its `Rule` objects from the
`policy` module. A test that loads `policy.py` a second time and evaluates with the default
project would fail the `isinstance` check on those rules, so the suite is run here in a copy of
the policy directory that holds such a file.
"""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]

PROJECT_POLICY = '''\
from policy import Rule

RULES = [Rule("deny", r"^kubectl\\s+delete\\b", "No cluster deletes.", "kubectl-delete")]
'''


class SuiteWithProjectPolicyTest(unittest.TestCase):
    def test_the_pr_wait_tests_pass_with_a_project_policy(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            shutil.copytree(REPO_ROOT / ".agents" / "policy", root / ".agents" / "policy",
                            ignore=shutil.ignore_patterns("__pycache__", "project_policy.py"))
            (root / "scripts").mkdir()
            shutil.copy(REPO_ROOT / "scripts" / "pr_wait.py", root / "scripts" / "pr_wait.py")
            # pr_wait.py calls gh through scripts/lib/commands.py (#1620).
            shutil.copytree(REPO_ROOT / "scripts" / "lib", root / "scripts" / "lib",
                            ignore=shutil.ignore_patterns("__pycache__"))
            (root / ".agents" / "policy" / "project_policy.py").write_text(PROJECT_POLICY)
            policy_dir = root / ".agents" / "policy"
            # The adapters run from the policy directory, where `from policy import Rule` resolves.
            env = {**os.environ, "PYTHONPATH": str(policy_dir)}
            result = subprocess.run(
                [sys.executable, "-m", "unittest", "test_pr_wait"],
                cwd=policy_dir / "tests", env=env, capture_output=True, text=True,
                timeout=150, check=False)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
