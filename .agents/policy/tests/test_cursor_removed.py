"""Cursor support is removed (#1390, Sprint 79d; template ADR 0071).

Grok Build is the one interface of that runtime: the Cursor adapter, its rule, its generated
role definitions, its tests and fixtures, the Cursor branches of the shared hooks and scripts,
and the Cursor lines of the template workflow are gone. `.cursor/hooks.json` is a hook file
that no subagent removes (template ADR 0068): test_cursor_hook_file_removed.py checks it.

These tests read the template checkout (its `scripts/install_migrations.json` and `VERSION`,
#1080) and skip elsewhere: an installed project may keep its own `.cursor/` files.

Run: python3 -m unittest discover -s .agents/policy/tests -p 'test_cursor_removed.py'
"""
import re
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

POLICY_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = POLICY_DIR.parents[1]
TESTS = ".agents/policy/tests"
# What marks a template checkout (#1080), as test_grok_rule.py reads it.
TEMPLATE_SOURCES = ("scripts/install_migrations.json", "VERSION")
TEMPLATE_CHECKOUT = (all((REPO_ROOT / name).is_file() for name in TEMPLATE_SOURCES)
                     and (REPO_ROOT / ".git").exists())
SKIP = "not the template checkout: an installed project may keep its own .cursor/ files"
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "template-ci.yml"

# AC1: the files and trees that are gone.
REMOVED = (
    ".cursor/rules/cursor-adapter.mdc",
    ".cursor/rules",
    ".cursor/agents",
    ".agents/policy/adapter_cursor.py",
    f"{TESTS}/test_adapter_cursor.py",
    f"{TESTS}/test_cursor_agents.py",
    f"{TESTS}/test_cursor_hook_env.py",
    f"{TESTS}/test_cursor_rule.py",
    f"{TESTS}/test_gate_on_stop_cursor.py",
    f"{TESTS}/test_gate_on_stop_cursor_native.py",
    f"{TESTS}/fixtures/cursor",
)
# AC1: what would import or run them.
RUNS_REMOVED = re.compile(
    r"adapter_cursor|--cursor-native|test_adapter_cursor|test_cursor_agents|test_cursor_hook_env"
    r"|test_cursor_rule|test_gate_on_stop_cursor|fixtures/cursor|cursor-adapter\.mdc")
CODE_SUFFIXES = (".py", ".sh", ".json", ".yml", ".yaml", ".toml")
# Code that may still name them, each with its reason.
RUNS_REMOVED_ALLOWED = {
    f"{TESTS}/test_cursor_removed.py": "this test names what is gone",
    f"{TESTS}/test_cursor_hook_file_removed.py": "it names the hook file that is gone",
    # An update removes the Cursor files and the retired template files (#1391): the migration
    # table lists them, and the update test writes them for the update to remove.
    "scripts/install_migrations.json": "#1391: the files an update removes",
    "tests/test_install_update.py": "#1391: the files an update removes",
    "tests/test_shipped_files.py": "it checks that an install ships no adapter_cursor.py",
    "tests/test_rule_repeats.py": "it writes a leftover Cursor rule that the check must not read",
    f"{TESTS}/test_gemini_adapter.py": "its docstring names the removed rule (history)",
}

# AC2: the files with no Cursor branch, alias, mirror or path, and the only lines that may
# still name Cursor in each (None: no line may).
AC2_FILES = {
    ".agents/policy/gate_on_stop.py": None,
    ".agents/policy/role_binding.py": None,
    # The file-tool and shell guards of `.cursor/hooks.json` stay: a project may keep that
    # hook file (79d.2 AC2), and Grok Build runs it while its Cursor compatibility is on. The
    # start gate of `cursor-agent` stays too: Grok Build's agent host runs under that name.
    ".agents/policy/policy.py": re.compile(r"\.cursor\b|cursor-agent"),
    ".agents/policy/adapter_grok.py": None,
    "scripts/agent_launch.py": None,
    "scripts/sync-claude-skills.sh": None,
    "scripts/lib/owns.py": None,
    # The AI-attribution patterns name the Cursor assistant, as they name the others.
    "scripts/pr_checks.py": re.compile(r"copilot\|gemini\|codex\|cursor"),
    "scripts/rule_repeats.py": None,
}

# AC4: every tracked file that may name cursor (case ignored), each with its reason. A path
# ending in `/` covers its tree. The list may shrink; a file that is not on it fails.
PINNED = {
    # GraphQL pagination cursors.
    "components/project-sync/": "GraphQL pagination cursors",
    "scripts/agent_threads.py": "GraphQL pagination cursors",
    f"{TESTS}/test_agent_threads.py": "GraphQL pagination cursors",
    # The AI-attribution patterns.
    "scripts/pr_checks.py": "the AI-attribution patterns",
    f"{TESTS}/test_pr_checks.py": "the AI-attribution patterns ('Cursor Agent', 'precursor-ci')",
    "scripts/agent_merge.py": "the AI-attribution patterns and the protected hook prefixes",
    f"{TESTS}/test_agent_merge.py": "the AI-attribution patterns and the protected hook prefixes",
    # protected_paths: `.cursor/` stays protected (template ADR 0071).
    ".agents/config.json": "protected_paths keeps .cursor/",
    "tests/test_install_protected.py": "protected_paths keeps .cursor/",
    # The kept guard of a project's `.cursor/hooks.json`, and the tests of that guard.
    ".agents/policy/policy.py": "the guard of a project's .cursor/hooks.json",
    f"{TESTS}/test_policy.py": "the guard of a project's .cursor/hooks.json",
    f"{TESTS}/test_adapters.py": "the guard of a project's .cursor/hooks.json, and a payload "
                                 "naming cursor_version that is judged like any other",
    f"{TESTS}/test_adapter_grok.py": "the guard of a project's .cursor/hooks.json",
    f"{TESTS}/test_gate_on_stop_deny_redo.py": "the guard of a project's .cursor/hooks.json",
    # The update's removal of the Cursor files and its notices (#1391), and the tests that a
    # project listing cursor is refused and that an install ships no Cursor file (#1390).
    "scripts/install.sh": "the update's Cursor file removal and notices (#1391)",
    "scripts/lib/install_steps.py": "the update's Cursor file removal, run for install.sh "
                                    "(#1391, #1616)",
    "scripts/install_migrations.json": "the Cursor files an update removes (#1391)",
    "tests/test_install_update.py": "the Cursor files an update removes (#1391)",
    "tests/install_support.py": "protected_paths keeps .cursor/",
    "tests/test_shipped_files.py": "an install ships no Cursor file; cursor is refused; the "
                                   "README checks pass without Cursor lines (#1391)",
    f"{TESTS}/test_runtime_table.py": "a runtimes list naming cursor is refused",
    # The decisions and the changelog history.
    ".agents/decisions/": "decision history",
    "CHANGELOG.md": "changelog history",
    # Data captured live from Grok Build, whose agent host is named cursor-agent.
    f"{TESTS}/fixtures/grok/": "captured Grok Build payloads and environment names",
    f"{TESTS}/fixtures/agy/e2e-cycle.md": "a live check record of 2026-11 (history)",
    # Launch and session records written before #1389 may name the runtime `cursor`; the
    # readers keep reading those rows (Sprint 79c, 79c.2 AC2).
    ".agents/policy/session_records.py": "records written before #1389 name cursor",
    "scripts/agent_records.py": "records written before #1389 name cursor",
    f"{TESTS}/test_agent_records.py": "records written before #1389 name cursor",
    "scripts/model_route.py": "it says --runtime cursor and a cursor entry are refused",
    f"{TESTS}/test_model_route.py": "it checks that --runtime cursor and a cursor entry are "
                                    "refused",
    # These tests name what is gone.
    f"{TESTS}/test_cursor_removed.py": "it names what is gone",
    f"{TESTS}/test_cursor_hook_file_removed.py": "it names the hook file that is gone",
    f"{TESTS}/test_agent_launch.py": "it checks that --runtime cursor is refused",
    f"{TESTS}/test_ci_workflow.py": "its docstrings say the Cursor rule and runtime are gone",
    f"{TESTS}/test_maintainer_verdict_removed.py": "its comment says the Cursor files are gone",
    # The documents and skills 79d.3 (#1392) aligned keep only these Cursor lines.
    "GEMINI.md": "the guard of a project's .cursor/hooks.json",
    "README.md": "protected_paths keeps .cursor/, and Grok Build's Cursor compatibility",
    ".agents/skills/agent-delivery/references/10-rules-and-their-enforcers.md":
        "protected_paths keeps .cursor/",
    ".claude/skills/agent-delivery/references/10-rules-and-their-enforcers.md":
        "protected_paths keeps .cursor/ (the generated mirror)",
    ".agents/skills/git-orchestration/references/3-conventional-commit-naming.md":
        "the AI-attribution patterns",
    ".claude/skills/git-orchestration/references/3-conventional-commit-naming.md":
        "the AI-attribution patterns (the generated mirror)",
    ".grok/rules/grok-adapter.md": "Grok Build's Cursor compatibility (compat.cursor.rules)",
    "tests/test_rule_repeats.py": "a leftover Cursor rule that the check must not read",
    "tests/evals/reviewer/": "case patches quote real diffs",
}


@unittest.skipUnless(TEMPLATE_CHECKOUT, SKIP)
class OwnedCursorLinesRemovedTest(unittest.TestCase):
    """AC4: the Cursor branches the extended Owns line names are gone (#1390, 2026-12-14)."""

    def test_the_claude_adapter_and_hook_io_name_no_cursor(self):
        for rel in (".agents/policy/adapter_claude.py", ".agents/policy/hook_io.py"):
            with self.subTest(path=rel):
                text = (REPO_ROOT / rel).read_text(encoding="utf-8")
                self.assertNotRegex(text, r"(?i)cursor")

    def test_the_router_and_the_installer_have_no_cursor_runtime(self):
        sys.path.insert(0, str(REPO_ROOT / "scripts"))
        import model_route
        self.assertNotIn("cursor", model_route.RUNTIMES)
        install = (REPO_ROOT / "scripts" / "install.sh").read_text(encoding="utf-8")
        table = install.split("RUNTIME_TABLE=", 1)[1].split("\nTABLE\n", 1)[0]
        self.assertNotRegex(table, r"(?m)^cursor\s")
        self.assertNotIn("migrate_cursor_hooks", install)


def tracked(*args):
    return subprocess.run(["git", "-C", str(REPO_ROOT), *args], capture_output=True,
                          text=True, check=False)


def pinned(path, table):
    return any(path == key or (key.endswith("/") and path.startswith(key)) for key in table)


@unittest.skipUnless(TEMPLATE_CHECKOUT, SKIP)
class CursorFilesRemovedTest(unittest.TestCase):
    """AC1: the Cursor files are gone, and no tracked code imports or runs them."""

    def test_each_cursor_file_and_tree_is_gone(self):
        for rel in REMOVED:
            with self.subTest(path=rel):
                self.assertFalse((REPO_ROOT / rel).exists(), f"{rel} still exists")
                self.assertEqual(tracked("ls-files", "--", rel).stdout, "",
                                 f"{rel} is still tracked")

    def test_no_tracked_code_imports_or_runs_them(self):
        result = tracked("grep", "-nE", RUNS_REMOVED.pattern)
        self.assertIn(result.returncode, (0, 1), result.stderr)
        found = [line for line in result.stdout.splitlines()
                 if line.split(":", 1)[0].endswith(CODE_SUFFIXES)
                 and not pinned(line.split(":", 1)[0], RUNS_REMOVED_ALLOWED)
                 and not line.startswith(".agents/decisions/")]
        self.assertEqual(found, [])


@unittest.skipUnless(TEMPLATE_CHECKOUT, SKIP)
class CursorBranchesRemovedTest(unittest.TestCase):
    """AC2: the shared hooks and scripts keep no Cursor branch, alias, mirror or path."""

    def test_no_line_names_cursor_but_the_kept_ones(self):
        for rel, allowed in AC2_FILES.items():
            text = (REPO_ROOT / rel).read_text(encoding="utf-8")
            left = [f"{rel}:{number}: {line.strip()}"
                    for number, line in enumerate(text.splitlines(), 1)
                    if re.search("cursor", line, re.IGNORECASE)
                    and not (allowed and allowed.search(line))]
            with self.subTest(path=rel):
                self.assertEqual(left, [])

    def test_the_launcher_refuses_the_cursor_runtime(self):
        sys.path.insert(0, str(REPO_ROOT / "scripts"))
        import agent_launch
        self.assertNotIn("cursor", agent_launch.RUNTIMES)
        self.assertFalse(hasattr(agent_launch, "RUNTIME_ALIASES"))
        # Parsed in process, never run: no launch is started.
        with self.assertRaises(agent_launch.LaunchError) as raised:
            agent_launch.parser().parse_args(["start", "--runtime", "cursor", "--role",
                                              "reviewer", "--pr", "1", "--brief-file", "b.md"])
        self.assertIn("invalid choice: 'cursor'", str(raised.exception))

    def test_the_mirrors_are_the_skills_mirror_and_the_grok_agents(self):
        sys.path.insert(0, str(REPO_ROOT / "scripts"))
        from lib import owns
        self.assertEqual(owns.GENERATED_MIRRORS, (".claude/skills/", ".grok/agents/"))


def step(name):
    """The `run:` script of the template workflow step `name`, dedented."""
    text = WORKFLOW.read_text(encoding="utf-8")
    body = text.split(f"- name: {name}", 1)[1]
    body = re.split(r"^      - name:", body, maxsplit=1, flags=re.MULTILINE)[0]
    script = body.split("run: |\n", 1)[1]
    return textwrap.dedent(script)


@unittest.skipUnless(TEMPLATE_CHECKOUT and WORKFLOW.is_file(), SKIP)
class WorkflowCursorLinesRemovedTest(unittest.TestCase):
    """AC3: no job or check names a Cursor file, and the neutrality check still works."""

    def test_the_workflow_names_no_cursor_file(self):
        lines = [f"{number}: {line.strip()}" for number, line in
                 enumerate(WORKFLOW.read_text(encoding="utf-8").splitlines(), 1)
                 if re.search("cursor", line, re.IGNORECASE)]
        self.assertEqual(lines, [])

    def run_neutrality(self, skill_text):
        script = step("Validate Runtime Neutrality of Shared Layer")
        with tempfile.TemporaryDirectory() as tmp:
            subprocess.run(["git", "init", "-q", tmp], check=True)
            Path(tmp, "AGENTS.md").write_text("# Contract\n\nShared rules.\n")
            skill = Path(tmp, ".agents", "skills", "demo")
            skill.mkdir(parents=True)
            (skill / "SKILL.md").write_text(skill_text)
            subprocess.run(["git", "-C", tmp, "add", "AGENTS.md", ".agents/skills/demo/SKILL.md"],
                           check=True)
            return subprocess.run(["bash", "-e", "-c", script], cwd=tmp, capture_output=True,
                                  text=True, check=False, timeout=60)

    def test_the_neutrality_check_fails_a_skill_naming_a_runtime_tool(self):
        for tool in ("AskUserQuestion", "invoke_subagent", "CLAUDE_PROJECT_DIR"):
            with self.subTest(tool=tool):
                result = self.run_neutrality(f"# Demo\n\nCall `{tool}` here.\n")
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn("runtime-specific references found in the shared layer",
                              result.stdout)
                self.assertIn(".grok/rules/grok-adapter.md", result.stdout)

    def test_the_neutrality_check_passes_a_neutral_skill(self):
        result = self.run_neutrality("# Demo\n\nRun the configured gates.\n")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Shared layer is runtime-neutral", result.stdout)


@unittest.skipUnless(TEMPLATE_CHECKOUT, SKIP)
class CursorSearchPinnedTest(unittest.TestCase):
    """AC4: a search of tracked files for cursor (case ignored) finds only the pinned files."""

    def test_every_match_is_pinned(self):
        result = tracked("grep", "-il", "cursor")
        self.assertIn(result.returncode, (0, 1), result.stderr)
        unpinned = [path for path in result.stdout.splitlines() if not pinned(path, PINNED)]
        self.assertEqual(unpinned, [])

    def test_every_pin_names_a_reason(self):
        for path, reason in PINNED.items():
            with self.subTest(path=path):
                self.assertTrue(reason.strip())


@unittest.skipUnless(TEMPLATE_CHECKOUT, SKIP)
class RuleRepeatsTreesTest(unittest.TestCase):
    """AC5: scripts/rule_repeats.py scans the Grok adapter rule, not the generated agents."""

    def setUp(self):
        sys.path.insert(0, str(REPO_ROOT / "scripts"))
        import rule_repeats
        self.rule_repeats = rule_repeats

    def test_the_scanned_trees_are_pinned(self):
        self.assertEqual(self.rule_repeats.TREES, (
            (".agents/skills", "**/*.md"), (".claude/agents", "*.md"), (".grok/rules", "*.md")))

    def test_the_grok_rule_is_read_and_the_generated_agents_are_not(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for rel in (".grok/rules/grok-adapter.md", ".grok/agents/reviewer.md",
                        ".claude/agents/reviewer.md", ".cursor/rules/cursor-adapter.mdc"):
                (root / rel).parent.mkdir(parents=True, exist_ok=True)
                (root / rel).write_text("# Rule\n")
            files = [str(path) for path in self.rule_repeats.rule_files(root)]
        self.assertEqual(files, [".claude/agents/reviewer.md", ".grok/rules/grok-adapter.md"])


if __name__ == "__main__":
    unittest.main()
