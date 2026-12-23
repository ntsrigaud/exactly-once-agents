"""Test runs leave the real agent records file untouched (#948).

The Lead reads `.agents/state/agent_records.jsonl` in the main checkout for stall and denial
diagnosis (`agent-delivery` Section 7). A test module that runs an adapter without pointing
AGENT_RECORDS_FILE (session_records.ENV_FILE) at a scratch file appends its fixtures there.

Each adapter test module runs here as a child process without ENV_FILE, so the module must
isolate itself, and with a `sitecustomize` hook on PYTHONPATH that every Python child it starts
inherits. The hook wraps `session_records._main_checkout` wherever that module is loaded from
(the policy directory or a test's copy of it): a records file that would land in this
repository's main checkout lands in a sentinel directory instead. A write the module would make
to the real file therefore makes the test fail, and never reaches the real file. A child started
with `-I`, `-S`, or an environment without PYTHONPATH escapes the hook.

Run: python3 -m unittest discover -s .agents/policy/tests -p 'test_records_isolation.py'
"""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tiers import slow

TESTS_DIR = Path(__file__).resolve().parent
POLICY_DIR = TESTS_DIR.parent
REPO_ROOT = POLICY_DIR.parents[1]
sys.path.insert(0, str(POLICY_DIR))

import session_records  # noqa: E402

REAL_ENV = "RECORDS_ISOLATION_REAL"
SENTINEL_ENV = "RECORDS_ISOLATION_SENTINEL"

GUARD = '''\
"""Redirect the agent records of this repository's main checkout to a sentinel (#948)."""
import importlib.abc
import importlib.machinery
import os
import sys
from pathlib import Path

_REAL = os.environ["{real}"]
_SENTINEL = Path(os.environ["{sentinel}"])


def _guard(module):
    original = module._main_checkout

    def _main_checkout(start):
        root = original(start)
        if root is not None and str(root) == _REAL:
            return _SENTINEL
        return root

    module._main_checkout = _main_checkout


class _RecordsFinder(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path, target=None):
        if name != "session_records":
            return None
        spec = importlib.machinery.PathFinder.find_spec(name, path)
        if spec is None or spec.loader is None:
            return spec
        execute = spec.loader.exec_module

        def exec_module(module):
            execute(module)
            _guard(module)

        spec.loader.exec_module = exec_module
        return spec


sys.meta_path.insert(0, _RecordsFinder())
'''.format(real=REAL_ENV, sentinel=SENTINEL_ENV)


def guarded_env(hook_dir, real, sentinel):
    """The environment of a guarded child: no ENV_FILE, the hook first on PYTHONPATH."""
    env = {k: v for k, v in os.environ.items() if k != session_records.ENV_FILE}
    env["PYTHONPATH"] = os.pathsep.join(filter(None, [str(hook_dir), env.get("PYTHONPATH")]))
    env[REAL_ENV] = str(real)
    env[SENTINEL_ENV] = str(sentinel)
    return env


def run_guarded(argv, real):
    """Run `argv` from REPO_ROOT under the guard; (result, sentinel records file or None)."""
    with tempfile.TemporaryDirectory() as tmp:
        hook_dir, sentinel = Path(tmp) / "hook", Path(tmp) / "sentinel"
        hook_dir.mkdir()
        sentinel.mkdir()
        (hook_dir / "sitecustomize.py").write_text(GUARD)
        result = subprocess.run(argv, cwd=REPO_ROOT, env=guarded_env(hook_dir, real, sentinel),
                                capture_output=True, text=True, timeout=170, check=False)
        written = sentinel / session_records.RECORDS_FILE
        return result, (written.read_text() if written.exists() else None)


def adapter_modules():
    return sorted(path.name for path in TESTS_DIR.glob("test_adapter_*.py"))


class RecordsIsolationTest(unittest.TestCase):
    def setUp(self):
        self.real = session_records._main_checkout(REPO_ROOT)
        if self.real is None:
            self.skipTest("not run from a git checkout")

    def test_the_guard_catches_a_write_to_the_real_records_file(self):
        # A record written from this checkout without ENV_FILE lands in the sentinel.
        script = ("import sys; sys.path.insert(0, %r); import session_records; "
                  "print(session_records.record_decision(%r, {}, 'deny', 'probe', 'probe'))"
                  % (str(POLICY_DIR), str(REPO_ROOT)))
        result, written = run_guarded([sys.executable, "-c", script], self.real)
        self.assertEqual(result.stdout.strip(), "True", result.stderr[-2000:])
        self.assertIsNotNone(written)
        self.assertIn('"reason": "probe"', written)

    # The slow tier (#1617): it re-runs every adapter test module in a child process.
    @slow
    def test_no_adapter_test_module_writes_the_real_records_file(self):
        modules = adapter_modules()
        self.assertIn("test_adapter_fail_closed.py", modules)
        for module in modules:
            with self.subTest(module=module):
                result, written = run_guarded(
                    [sys.executable, "-m", "unittest", "discover", "-s", str(TESTS_DIR),
                     "-t", str(TESTS_DIR), "-p", module], self.real)
                self.assertEqual(result.returncode, 0, result.stderr[-2000:])
                self.assertIsNone(written, f"{module} wrote the real agent records file "
                                           f"(set {session_records.ENV_FILE}):\n{written}")


if __name__ == "__main__":
    unittest.main()
