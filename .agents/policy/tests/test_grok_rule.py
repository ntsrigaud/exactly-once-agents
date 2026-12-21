"""Tests for the Grok Build adapter rule, `.grok/rules/grok-adapter.md` (#1232 AC5).

Grok Build always scans `.grok/rules/` and loads a `*.md` rule whole, whatever its frontmatter
says (user guide `~/.grok/docs/user-guide/12-project-rules.md`:34 and :48, grok 2.0.15). The rule
carries the launch route, the role definitions, the
delivery preflight line (an allowing `UserPromptSubmit` hook's output is discarded under Grok,
10-hooks.md:121, so the prompt hook cannot add it), the identity sentence, and that `CLAUDE.md`,
which Grok also loads (12-project-rules.md:21), is the Claude Code adapter below its first line.
`scripts/sync-claude-skills.sh --check` checks it beside the generated `.grok/agents/`.

The installer ships the rule to every project whose `runtimes` lists grok (#1391), so these
tests run wherever Grok Build is listed. A role a project adds to `.claude/agents/` may be named
in a rule of its own, any `.grok/rules/*.md`, which Grok Build loads whole too (#1392).

Run: python3 -m unittest discover -s .agents/policy/tests -p 'test_grok_rule.py'
"""
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

POLICY_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = POLICY_DIR.parents[1]
sys.path.insert(0, str(POLICY_DIR / "tests"))

import runtime_table  # noqa: E402

RULE = REPO_ROOT / ".grok" / "rules" / "grok-adapter.md"
SYNC = REPO_ROOT / "scripts" / "sync-claude-skills.sh"
PREFLIGHT = ("Delivery preflight: load agent-delivery Section 1 and agile-workflow Section 3 "
             "before acting.")


def roles_not_named(root):
    """The `.grok/agents/<role>.md` of each `.claude/agents/` role under `root` that no
    `.grok/rules/*.md` names (#1392 AC9), as `scripts/sync-claude-skills.sh --check` reads them:
    a rule file reached through a symbolic link is not read."""
    rules = root / ".grok" / "rules"
    texts = [path.read_text(encoding="utf-8") for path in sorted(rules.glob("*.md"))
             if path.is_file() and not path.is_symlink()]
    return [f"`.grok/agents/{source.name}`"
            for source in sorted((root / ".claude" / "agents").glob("*.md"))
            if not any(f"`.grok/agents/{source.name}`" in text for text in texts)]


@runtime_table.skip_unless_listed("grok")
class GrokRuleTest(unittest.TestCase):
    def text(self):
        self.assertTrue(RULE.is_file(), ".grok/rules/grok-adapter.md is missing")
        return RULE.read_text(encoding="utf-8")

    def test_the_rule_carries_the_delivery_preflight_line(self):
        # #1220 relies on it: the prompt hook's added context never reaches a Grok session.
        text = self.text()
        self.assertIn(PREFLIGHT, text)
        self.assertIn("10-hooks.md:121", text)

    def test_a_grok_rule_names_each_generated_role_definition(self):
        # The template rule names the template's roles; a project's own role may be named in a
        # rule of its own (#1392 AC9).
        text = self.text()
        self.assertIn("scripts/sync-claude-skills.sh", text)
        self.assertEqual(roles_not_named(REPO_ROOT), [])

    def test_the_rule_states_the_launch_route_and_the_worktree_fallback(self):
        text = self.text()
        # #1392 AC8: the spawn tool grok 2.0.15 offers is `Task` (#1429 live check).
        for phrase in ("`Task`", "`subagent_type`", "16-subagents.md:71",
                       "`isolation: worktree`", "16-subagents.md:155", "git worktree add",
                       "`agent-delivery` Section 7, Isolation the runtime does not enforce",
                       "`subagentType`", "`review_agents`", "`read_only_agents`"):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, text)

    def test_the_rule_states_the_identity_check(self):
        text = self.text()
        self.assertIn("**Agent identity** (`setup` Section 7, item 4)", text)
        self.assertIn("identity check before its first write", text)

    def test_the_rule_sets_claude_md_aside_below_its_first_line(self):
        text = self.text()
        self.assertIn("`CLAUDE.md`", text)
        self.assertIn("below its first line", text)
        self.assertIn("Claude Code adapter", text)
        self.assertIn("12-project-rules.md:21", text)

    def test_the_rule_is_a_markdown_file_without_frontmatter(self):
        # A `*.md` rule loads whole whatever its frontmatter says (12-project-rules.md:48).
        text = self.text()
        self.assertEqual(RULE.suffix, ".md")
        self.assertTrue(text.startswith("# Grok Build Adapter\n"))


class GrokRuleCheckTest(unittest.TestCase):
    """The sync script checks the rule on a scratch root (AC5)."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root)
        skill = self.root / ".agents" / "skills" / "demo"
        skill.mkdir(parents=True)
        (skill / "SKILL.md").write_text("---\nname: demo\ndescription: Demo.\n---\n")
        agents = self.root / ".claude" / "agents"
        agents.mkdir(parents=True)
        (agents / "reviewer.md").write_text(
            "---\nname: reviewer\ndescription: Reviews.\ntools: Bash, Read\n---\n\nReview.\n")
        installer = self.root / "scripts" / "install.sh"
        installer.parent.mkdir()
        shutil.copyfile(runtime_table.INSTALLER, installer)
        self.rule = self.root / ".grok" / "rules" / "grok-adapter.md"

    def sync(self, *args):
        return subprocess.run([str(SYNC), "--root", str(self.root), *args],
                              capture_output=True, text=True, timeout=60)

    def make_template(self):
        (self.root / "VERSION").write_text("0.0.0\n")
        (self.root / "scripts" / "install_migrations.json").write_text("[]\n")

    def test_a_template_checkout_without_the_rule_fails_the_check(self):
        self.make_template()
        self.assertEqual(self.sync().returncode, 0)
        result = self.sync("--check")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(".grok/rules/grok-adapter.md is missing", result.stderr)

    def test_a_rule_without_a_role_or_the_preflight_line_fails_the_check(self):
        self.assertEqual(self.sync().returncode, 0)
        self.rule.parent.mkdir(parents=True)
        for text, missing in ((PREFLIGHT + "\n", "`.grok/agents/reviewer.md`"),
                              ("`.grok/agents/reviewer.md`\n", "the delivery preflight line")):
            with self.subTest(missing=missing):
                self.rule.write_text(text)
                result = self.sync("--check")
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn(missing, result.stderr)
        self.rule.write_text(f"`.grok/agents/reviewer.md`\n\n{PREFLIGHT}\n")
        result = self.sync("--check")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(".grok/rules/grok-adapter.md names", result.stdout)

    def test_a_project_without_the_rule_fails_the_check(self):
        # #1392 AC9: the installer ships the rule for a project that lists grok (#1391), so a
        # project without it fails as the template does, and no message says it is not shipped.
        self.assertEqual(self.sync().returncode, 0)
        result = self.sync("--check")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(".grok/rules/grok-adapter.md is missing", result.stderr)
        self.assertNotIn("does not ship", result.stdout + result.stderr)

    def test_a_role_named_in_another_rule_passes_the_check(self):
        # #1392 AC9: a project's own role may be named in a rule of its own, not the template's.
        self.assertEqual(self.sync().returncode, 0)
        self.rule.parent.mkdir(parents=True)
        self.rule.write_text(f"{PREFLIGHT}\n")
        (self.rule.parent / "project.md").write_text("`.grok/agents/reviewer.md`\n")
        result = self.sync("--check")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(".grok/rules/", result.stdout)
        self.assertNotIn("does not ship", result.stdout + result.stderr)

    def test_runtimes_without_grok_checks_no_rule(self):
        self.make_template()
        (self.root / ".agents" / "config.json").write_text(json.dumps({"runtimes": ["claude"]}))
        self.assertEqual(self.sync().returncode, 0)
        result = self.sync("--check")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


class ProjectRolesTest(unittest.TestCase):
    """#1392 AC9: the installed rule test accepts a role named in any `.grok/rules/*.md`."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root)
        agents = self.root / ".claude" / "agents"
        agents.mkdir(parents=True)
        for name in ("reviewer", "deployer"):
            (agents / f"{name}.md").write_text(f"---\nname: {name}\ndescription: D.\n---\n")
        self.rules = self.root / ".grok" / "rules"
        self.rules.mkdir(parents=True)
        (self.rules / "grok-adapter.md").write_text("`.grok/agents/reviewer.md`\n")

    def test_a_role_no_rule_names_is_reported(self):
        self.assertEqual(roles_not_named(self.root), ["`.grok/agents/deployer.md`"])

    def test_a_role_named_in_a_project_rule_is_named(self):
        (self.rules / "project.md").write_text("`.grok/agents/deployer.md`\n")
        self.assertEqual(roles_not_named(self.root), [])


if __name__ == "__main__":
    unittest.main()
