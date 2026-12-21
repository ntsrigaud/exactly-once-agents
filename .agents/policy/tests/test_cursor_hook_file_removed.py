"""The Cursor hook file is gone from the template (#1390 AC1, Sprint 79d; template ADR 0071).

`.cursor/hooks.json` is a hook file: no subagent removes it (template ADR 0068), so the Lead
deleted it from the main session, in its own commit on the ticket branch. With it the whole
`.cursor/` directory is gone from the template; `.cursor/` stays in `protected_paths`, and the
policy keeps guarding a project's own `.cursor/hooks.json`.

These tests read the template checkout (its `scripts/install_migrations.json` and `VERSION`,
#1080) and skip elsewhere: an installed project may keep its own hook file (79d.2 AC2).

Run: python3 -m unittest discover -s .agents/policy/tests -p 'test_cursor_hook_file_removed.py'
"""
import subprocess
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
TEMPLATE_SOURCES = ("scripts/install_migrations.json", "VERSION")
TEMPLATE_CHECKOUT = (all((REPO_ROOT / name).is_file() for name in TEMPLATE_SOURCES)
                     and (REPO_ROOT / ".git").exists())


@unittest.skipUnless(TEMPLATE_CHECKOUT, "not the template checkout: an installed project may "
                                        "keep its own .cursor/hooks.json")
class CursorHookFileRemovedTest(unittest.TestCase):
    def test_the_hook_file_is_gone(self):
        self.assertFalse((REPO_ROOT / ".cursor" / "hooks.json").exists())

    def test_no_cursor_file_is_tracked(self):
        result = subprocess.run(["git", "-C", str(REPO_ROOT), "ls-files", "--", ".cursor"],
                                capture_output=True, text=True, check=True)
        self.assertEqual(result.stdout, "")


if __name__ == "__main__":
    unittest.main()
