"""Tests for the shipped Grok Build sandbox profile, `.grok/sandbox.toml` (#1722 AC1).

Decision 2 of template ADR 0070 (layer A): the template ships a `.grok/sandbox.toml` profile that
denies writes to the same paths as the Claude Code sandbox, off unless the user turns it on.
Those paths are the Claude Code sandbox's default protection the decision names (`.git/config`,
`.git/hooks/`, and the `.claude` settings files), which Grok Build documents no default for, and
the `denyWrite` entries it adds: the main checkout's `.agents/hooks.json`, `.grok/hooks/`,
`.neo/config.toml`, and the verdict record (`policy.VERDICT_RECORD` under the git directory).
The decision's hook file of the removed runtime is left out (template ADR 0071). `DENY_WRITE`
below is that list, the single source of these tests; once `.claude/settings.json` carries a
`sandbox.filesystem.denyWrite` list (#1721), the last test also checks the profile against it.

What template ADR 0070 confirms of the format: custom profiles live in `.grok/sandbox.toml` with
`deny = [...]`, selected by `[sandbox] profile` in `config.toml`, `--sandbox`, or
`GROK_SANDBOX`, and the sandbox is off by default. So the file holds only a `deny` list. How
Grok Build names and nests a profile in the file, and whether `deny` covers writes only, are
unconfirmed (`setup` Section 12), and so is its protection of the main repository's `.git` from
a linked worktree (template ADR 0070, open question 11).

The installer writes the profile once, for a project whose `runtimes` lists grok, so these tests
run wherever Grok Build is listed. A project may add paths to its own profile: the tests require
the decision's paths, not only them.

Run: python3 -m unittest discover -s .agents/policy/tests -p 'test_grok_sandbox_profile.py'
"""
import json
import sys
import tomllib
import unittest
from pathlib import PurePosixPath, Path

POLICY_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = POLICY_DIR.parents[1]
sys.path.insert(0, str(POLICY_DIR))
sys.path.insert(0, str(POLICY_DIR / "tests"))

import policy  # noqa: E402
import runtime_table  # noqa: E402

PROFILE = REPO_ROOT / ".grok" / "sandbox.toml"
CLAUDE_SETTINGS = REPO_ROOT / ".claude" / "settings.json"

# Decision 2 of template ADR 0070: the Claude Code sandbox's default protection it names, then the
# denyWrite entries it adds, each relative to the main checkout.
DEFAULT_PROTECTION = (".git/config", ".git/hooks/", ".claude/settings.json",
                      ".claude/settings.local.json")
DENY_WRITE = (".agents/hooks.json", ".grok/hooks/", ".neo/config.toml",
              f".git/{policy.VERDICT_RECORD}")
# Decision 2 of template ADR 0070 keeps these writable: the Lead's own scripts write them from the shell,
# and the Lead's `git pull` rewrites the code directories.
WRITABLE = (".agents/state/", ".agents/policy/", "scripts/")


def normal(path):
    """A path as a tuple of its parts, without a leading `./` or a trailing `/`."""
    return PurePosixPath(path.removeprefix("./")).parts


@runtime_table.skip_unless_listed("grok")
class GrokSandboxProfileTest(unittest.TestCase):
    def profile(self):
        self.assertTrue(PROFILE.is_file(), ".grok/sandbox.toml is missing")
        return tomllib.loads(PROFILE.read_text(encoding="utf-8"))

    def deny(self):
        deny = self.profile().get("deny")
        self.assertIsInstance(deny, list, ".grok/sandbox.toml has no deny list")
        for entry in deny:
            self.assertIsInstance(entry, str)
            self.assertTrue(entry.strip(), "an empty deny entry")
        return deny

    def test_the_profile_holds_only_a_deny_list(self):
        # Only what template ADR 0070 confirms of the format: no profile name, no nesting.
        self.assertEqual(list(self.profile()), ["deny"])

    def test_it_denies_the_claude_code_default_protection(self):
        deny = {normal(entry) for entry in self.deny()}
        for path in DEFAULT_PROTECTION:
            with self.subTest(path=path):
                self.assertIn(normal(path), deny)

    def test_it_denies_each_claude_code_deny_write_path(self):
        deny = {normal(entry) for entry in self.deny()}
        for path in DENY_WRITE:
            with self.subTest(path=path):
                self.assertIn(normal(path), deny)

    def test_the_verdict_record_is_the_one_the_hook_writes(self):
        self.assertEqual(policy.VERDICT_RECORD, "agents/verdicts.jsonl")

    def test_it_keeps_the_paths_the_lead_writes_writable(self):
        deny = [normal(entry) for entry in self.deny()]
        for path in WRITABLE:
            with self.subTest(path=path):
                self.assertNotIn(normal(path), deny)
                self.assertEqual([entry for entry in deny
                                  if entry[:len(normal(path))] == normal(path)], [])

    def test_each_entry_is_listed_once(self):
        deny = [normal(entry) for entry in self.deny()]
        self.assertEqual(len(deny), len(set(deny)))

    def test_it_covers_the_claude_code_settings_deny_write_list(self):
        # #1721 adds the list to .claude/settings.json; until then there is nothing to compare
        # (a return, not a skip, so the suite's skip count holds). An entry anchored outside the
        # checkout (`/`, `//`, `~/`) matches a profile path its trailing parts end with.
        if not CLAUDE_SETTINGS.is_file():
            return
        settings = json.loads(CLAUDE_SETTINGS.read_text(encoding="utf-8"))
        listed = settings.get("sandbox", {}).get("filesystem", {}).get("denyWrite")
        if listed is None:
            return
        deny = {normal(entry) for entry in self.deny()}
        for entry in listed:
            with self.subTest(entry=entry):
                parts = normal(entry)
                self.assertTrue(any(parts[-len(path):] == path for path in deny),
                                f"{entry} is denied to Claude Code but not in .grok/sandbox.toml")


if __name__ == "__main__":
    unittest.main()
