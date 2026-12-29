"""The template ships the Claude Code sandbox block of template ADR 0070, switched off (#1721 AC1).

Decision 2 of template ADR 0070, layer A, as amended by template ADR 0076: `.claude/settings.json`
carries the sandbox block with `enabled: false`, since a sandboxed session cannot run the delivery
procedure's worktree and checkout steps yet (#1774). The other keys are the ones a maintainer gets
on turning it on: `failIfUnavailable` and `allowUnsandboxedCommands: false`, so a Bash command
never runs outside the sandbox (`setup` Section 11). The sandbox's default protection makes `.git/config`, `.git/hooks/`, and the
`.claude` settings files read-only; `filesystem.denyWrite` adds the main checkout's other hook
files and the verdict record. The verdict file is denied alone, not `.git/agents/`, since the
launch record and the merge decision log beside it stay writable to the Lead's scripts (a
denied file covers its exact path only, live check Q6 in `docs/enforcement-live-checks.md`).
`.agents/state/`, `.agents/policy/`, and `scripts/` stay writable: the Lead's scripts and
`git pull` write them. `filesystem` has no `allowWrite` key: `.git/worktrees` is a protected path
that `allowWrite` does not reopen (the Lead's live check of 2026-12-24 on #1768), so with the
block on the maintainer runs `agents_clean.py --apply` outside Claude Code (`agent-delivery`
Section 9, One cleanup path; `setup` Section 11, The Worktrees Directory). The network
allows the GitHub hosts git and `gh` need (live check Q2).
`allowNestedUserNamespaces` stays unset anywhere in the file, since it voids the protected paths.
The entry template ADR 0070 names for the hook file of a runtime the template no longer supports
is left out (template ADR 0071).

`departures` names each way a settings object differs from that; the tests check the template's
file has none and that each departure is named. The file check reads the template checkout only
(its `scripts/install_migrations.json` and `VERSION`, #1080): an installed project's settings
merge keeps its own `sandbox` values (#1721 AC3).

Run: python3 -m unittest discover -s .agents/policy/tests -p 'test_claude_sandbox_settings.py'
"""
import copy
import json
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
SETTINGS = REPO_ROOT / ".claude" / "settings.json"
TEMPLATE_SOURCES = ("scripts/install_migrations.json", "VERSION")
TEMPLATE_CHECKOUT = all((REPO_ROOT / name).is_file() for name in TEMPLATE_SOURCES)

# Decision 2 of template ADR 0070: the main checkout's hook files and the verdict record.
DENY_WRITE = ["./.agents/hooks.json", "./.grok/hooks", "./.neo/config.toml",
              "./.git/agents/verdicts.jsonl"]
# What the Lead's own scripts and `git pull` write from Bash: never denied.
WRITABLE = (".agents/state", ".agents/policy", "scripts", ".git/agents/launches.jsonl",
            ".git/agents/merge-decisions.jsonl")
GITHUB_HOSTS = ("github.com", "api.github.com", "*.githubusercontent.com", "codeload.github.com",
                "uploads.github.com")
NESTED = "allowNestedUserNamespaces"

# The block the template ships, which `departures` finds no fault with.
EXPECTED = {
    "enabled": False,
    "failIfUnavailable": True,
    "allowUnsandboxedCommands": False,
    "filesystem": {"denyWrite": DENY_WRITE},
    "network": {"allowedDomains": list(GITHUB_HOSTS)},
}


def _keys(value):
    """Every key of every mapping nested in `value`."""
    if isinstance(value, dict):
        for key, item in value.items():
            yield key
            yield from _keys(item)
    elif isinstance(value, list):
        for item in value:
            yield from _keys(item)


def _bare(path):
    """`path` without a leading `./` or `/`."""
    return path[2:] if path.startswith("./") else path.lstrip("/")


def departures(settings):
    """Each way the settings object `settings` differs from template ADR 0070's sandbox."""
    found = []
    if NESTED in set(_keys(settings)):
        found.append(f"{NESTED} is set")
    sandbox = settings.get("sandbox")
    if not isinstance(sandbox, dict):
        return found + ["no sandbox block"]
    if sandbox.get("enabled") is not False:
        found.append(f"sandbox.enabled is {sandbox.get('enabled')!r}, not false: the block ships "
                     "off until #1774 makes the delivery steps work under it (template ADR 0076; "
                     "setup Section 11)")
    for key, value in (("failIfUnavailable", True), ("allowUnsandboxedCommands", False)):
        if sandbox.get(key) is not value:
            found.append(f"sandbox.{key} is not {json.dumps(value)}")
    if sandbox.get("excludedCommands"):
        found.append("sandbox.excludedCommands is not empty")
    filesystem = sandbox.get("filesystem") or {}
    deny = filesystem.get("denyWrite")
    if not isinstance(deny, list) or sorted(deny) != sorted(DENY_WRITE):
        found.append(f"sandbox.filesystem.denyWrite is {deny!r}, not {DENY_WRITE!r}")
    if "allowWrite" in filesystem:
        found.append(f"sandbox.filesystem.allowWrite is set ({filesystem['allowWrite']!r}): "
                     "it cannot reopen the protected `.git/worktrees`, and the maintainer runs "
                     "the cleanup outside Claude Code (setup Section 11, The Worktrees "
                     "Directory; the Lead's live check of 2026-12-24 on #1768)")
    for entry in deny if isinstance(deny, list) else []:
        for kept in WRITABLE:
            if kept == _bare(entry) or kept.startswith(_bare(entry).rstrip("/") + "/") \
                    or _bare(entry).startswith(kept + "/"):
                found.append(f"sandbox.filesystem.denyWrite entry {entry} covers {kept}")
    domains = (sandbox.get("network") or {}).get("allowedDomains") or []
    for host in GITHUB_HOSTS:
        if host not in domains:
            found.append(f"sandbox.network.allowedDomains lacks {host}")
    return found


@unittest.skipUnless(TEMPLATE_CHECKOUT, "not the template checkout: a project's settings merge "
                                        "keeps its own sandbox values (#1721 AC3)")
class TemplateSandboxSettingsTest(unittest.TestCase):
    def test_the_template_settings_ship_the_sandbox_off_with_the_adr_paths(self):
        settings = json.loads(SETTINGS.read_text(encoding="utf-8"))
        self.assertEqual(departures(settings), [])


class DeparturesTest(unittest.TestCase):
    """`departures` names each change from the expected block, so the file check fails on it."""

    def settings(self, change=None):
        sandbox = copy.deepcopy(EXPECTED)
        if change:
            change(sandbox)
        return {"sandbox": sandbox}

    def test_the_expected_block_has_no_departure(self):
        self.assertEqual(departures(self.settings()), [])

    def test_each_change_is_a_departure(self):
        changes = {
            "no sandbox": None,
            "enabled true": lambda s: s.update(enabled=True),
            "enabled missing": lambda s: s.pop("enabled"),
            "enabled a string": lambda s: s.update(enabled="false"),
            "failIfUnavailable false": lambda s: s.update(failIfUnavailable=False),
            "unsandboxed allowed": lambda s: s.update(allowUnsandboxedCommands=True),
            "unsandboxed missing": lambda s: s.pop("allowUnsandboxedCommands"),
            "excluded command": lambda s: s.update(excludedCommands=["git pull"]),
            "nested namespaces": lambda s: s.update(allowNestedUserNamespaces=False),
            "nested namespaces deeper": lambda s: s["filesystem"].update(
                allowNestedUserNamespaces=True),
            "a deny entry missing": lambda s: s["filesystem"]["denyWrite"].pop(),
            "the verdict directory": lambda s: s["filesystem"]["denyWrite"].append(
                "./.git/agents"),
            "the state directory": lambda s: s["filesystem"]["denyWrite"].append(
                "./.agents/state"),
            "the policy directory": lambda s: s["filesystem"]["denyWrite"].append(
                "./.agents/policy/"),
            "a policy file": lambda s: s["filesystem"]["denyWrite"].append(
                "./.agents/policy/policy.py"),
            "the scripts directory": lambda s: s["filesystem"]["denyWrite"].append("scripts"),
            "an entry template ADR 0070 does not name": lambda s: s["filesystem"][
                "denyWrite"].append("./.agents/config.json"),
            "allowWrite the worktrees directory": lambda s: s["filesystem"].update(
                allowWrite=["./.git/worktrees"]),
            "allowWrite empty": lambda s: s["filesystem"].update(allowWrite=[]),
            "allowWrite a string": lambda s: s["filesystem"].update(
                allowWrite="./.git/worktrees"),
            "allowWrite the git directory": lambda s: s["filesystem"].update(
                allowWrite=["./.git"]),
            "no filesystem": lambda s: s.pop("filesystem"),
            "no network": lambda s: s.pop("network"),
            "a GitHub host missing": lambda s: s["network"]["allowedDomains"].remove(
                "api.github.com"),
        }
        for name, change in changes.items():
            with self.subTest(change=name):
                settings = {} if change is None else self.settings(change)
                self.assertNotEqual(departures(settings), [])

    def test_nested_namespaces_outside_the_sandbox_block_is_a_departure(self):
        settings = self.settings()
        settings["permissions"] = {"allowNestedUserNamespaces": True}
        self.assertEqual(departures(settings), [f"{NESTED} is set"])


if __name__ == "__main__":
    unittest.main()
