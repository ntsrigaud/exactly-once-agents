"""A read-only agent runs the PR title check (#1223, #1406, template ADR 0016).

`python3 scripts/pr_checks.py --local <base> --title "<title>"` is a `review_commands` line
(_review_script) whose title argument is quoted: a Conventional Commit title holds `(` and
`)`, and may hold `'`, `;`, `|`, or `#`. Inside quotes those characters are text to the shell,
so the line is allowed; outside quotes they still split, redirect, or comment the line, and a
`$` or a backtick inside double quotes still expands, so those lines stay denied.

Run: python3 -m unittest discover -s .agents/policy/tests -p 'test_reviewer_title_check.py'
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import policy  # noqa: E402
# Every evaluation here judges the template's rules, never a project's own file (#1314).
from policy_isolation import setUpModule  # noqa: E402,F401

CHECK = "python3 scripts/pr_checks.py --local feat/sprint-80-x"
ROOT = Path(__file__).resolve().parents[3]
TEMPLATE = (ROOT / ".github" / "workflows" / "template-ci.yml").exists()


class ReviewerQuotedTitleTest(unittest.TestCase):
    """AC1, AC2, AC4: a quoted title is one word the shell does not read; nothing else is."""

    CONFIG = {"review_commands": ["python3 scripts/pr_checks.py --local *",
                                  "python3 scripts/agent_merge.py *"]}

    ALLOWED = [
        CHECK + ' --title "fix(scripts): let Reviewers run the PR title check"',
        CHECK + " --title \"fix(policy): allow the Reviewer's title check\"",
        CHECK + " --title \"fix(policy): it's quoted\" --body-file /tmp/pr_1223.md",
        CHECK + " --body-file /tmp/pr.md --title \"fix(policy): it's quoted\"",
        CHECK + " --title 'fix(policy): single-quoted (x)'",
        CHECK + ' --title "feat(x)!: a; b | c & d > e < f # g"',
        CHECK + ' --title "fix(x): a \\"quoted\\" word"',
        CHECK + " --title 'fix(x): `id` and $(id) are text here'",
        CHECK + " --title 'fix(x): it'\\''s'",
        CHECK + ' --title "fix(#1223): x"',
        "time " + CHECK + ' --title "fix(x): y"',
    ]

    DENIED = [
        # `$` or a backtick inside double quotes: the shell expands it.
        CHECK + ' --title "fix(x): $(id)"',
        CHECK + ' --title "fix(x): `id`"',
        CHECK + ' --title "fix(x): $HOME"',
        CHECK + ' --title "fix(x): ${HOME}"',
        CHECK + ' --title "fix(x): $((1+1))"',
        CHECK + ' --title "fix(x): \\$(id)"',
        CHECK + ' --title "fix(x): \\`id\\`"',
        CHECK + ' --title "a; $(id) | b"',
        # The same characters outside quotes: they split, redirect, or comment the line.
        CHECK + " --title fix(x): y",
        CHECK + " --title a; git push origin x",
        CHECK + ' --title "a"; git push origin x',
        CHECK + ' --title "a" && git push origin x',
        CHECK + ' --title "a" || git push origin x',
        CHECK + ' --title "a" | tail -n 1',
        CHECK + ' --title "a" > /tmp/out',
        CHECK + ' --title "a" >> scripts/pr_checks.py',
        CHECK + ' --title "a" < /tmp/in',
        CHECK + ' --title "a" &',
        CHECK + ' --title "a" # comment',
        CHECK + ' --title "a" <(id)',
        CHECK + " --title \\(x\\)",
        CHECK + " --title a\\;b",
        CHECK + " --title $'a\\x3bb'",
        CHECK + ' --title $"a"',
        CHECK + ' --title "a"$(id)',
        CHECK + ' --title "a" --body-file "$(mktemp)"',
        CHECK + ' --title "a" --body-file $HOME/x',
        CHECK + ' --title "a" *.md',
        CHECK + ' --title "a" `id`',
        # A line break, a carriage return, or an open quote, quoted or not.
        CHECK + ' --title "a\nb"',
        CHECK + " --title 'a\rb'",
        CHECK + ' --title "a"\ngit push origin x',
        CHECK + ' --title "unclosed (x)',
        CHECK + " --title 'unclosed (x)",
        CHECK + " --title 'a'\"b",
        # Another script, path, or form than the entry names.
        "python3 scripts/pr_checks.py --title \"fix(x): y\"",
        "python3 scripts/other.py --local x --title \"fix(x): y\"",
        "python3 scripts/agent_merge.py 1 --title \"fix(x): y\"",
        "python3 \"scripts/pr_checks.py\" --local x --title \"fix(x): y\"",
        "python3 ./scripts/pr_checks.py --local x --title \"fix(x): y\"",
        "python3 -I scripts/pr_checks.py --local x --title \"fix(x): y\"",
        "env python3 scripts/pr_checks.py --local x --title \"fix(x): y\"",
        "bash -c 'python3 scripts/pr_checks.py --local x --title \"fix(x): y\"'",
        "(python3 scripts/pr_checks.py --local x --title \"fix(x): y\")",
    ]

    # The three escape cases of #1457 that _shell_read_characters handles (review of PR #1449):
    # each title alone, then followed by what the shell reads. The last line of each case
    # ends with a quote in a comment: a matcher that took the escape the other way would
    # read the pipe and the comment as quoted text and allow the line.
    ESCAPES = {
        # `\\` in double quotes is one backslash, so the next `"` closes the title.
        "a double-quoted title ending in an escaped backslash": [
            (CHECK + ' --title "fix(x): a\\\\"', "allow"),
            (CHECK + ' --title "fix(x): a\\\\ ; b"', "allow"),
            (CHECK + ' --title "fix(x): a\\\\"; git push origin x', "deny"),
            (CHECK + ' --title "fix(x): a\\\\" | tail -n 1', "deny"),
            (CHECK + ' --title "fix(x): a\\\\" # c', "deny"),
            (CHECK + ' --title "fix(x): a\\\\" | tail -n 1 # "', "deny"),
        ],
        # `\"` outside quotes is a literal quote that opens nothing, so `;` or `|` still splits.
        "an escaped double quote outside quotes around an operator": [
            (CHECK + ' --title \\"a;b\\"', "deny"),
            (CHECK + ' --title \\"fix(x): a; b\\"', "deny"),
            (CHECK + ' --title \\"a | tail -n 1 # "', "deny"),
        ],
        # A backslash in single quotes is text and escapes nothing, so the next `'` closes.
        "a single-quoted title with a backslash before its closing quote": [
            (CHECK + " --title 'fix(x): a\\'", "allow"),
            (CHECK + " --title 'fix(x): a\\' # c", "deny"),
            (CHECK + " --title 'fix(x): a\\' | tail # c", "deny"),
            (CHECK + " --title 'fix(x): a\\' | tail -n 1 # '", "deny"),
        ],
    }

    def decide(self, command, agent="reviewer", config=None, is_script=lambda path: True):
        return policy.evaluate(command, self.CONFIG if config is None else config,
                               agent=agent, project=None, is_script=is_script)

    def test_a_quoted_title_is_allowed_for_the_reviewer(self):
        for cmd in self.ALLOWED:
            with self.subTest(cmd=cmd):
                decision = self.decide(cmd)
                self.assertEqual(decision.action, "allow", decision.reason)

    def test_every_other_form_is_denied_for_the_reviewer(self):
        for cmd in self.DENIED:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.decide(cmd).action, "deny")

    def test_the_escape_cases_keep_the_judgment_the_matcher_gives(self):
        for name, lines in self.ESCAPES.items():
            for cmd, action in lines:
                with self.subTest(case=name, cmd=cmd[len(CHECK):]):
                    decision = self.decide(cmd)
                    self.assertEqual(decision.action, action, decision.reason)

    def test_it_follows_the_configured_read_only_agents(self):
        config = dict(self.CONFIG, read_only_agents=["auditor"])
        self.assertEqual(self.decide(self.ALLOWED[1], "auditor", config).action, "allow")
        for cmd in self.DENIED:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.decide(cmd, "auditor", config).action, "deny")

    def test_without_the_entry_or_the_adapter_check_the_title_is_denied(self):
        for cmd in self.ALLOWED:
            with self.subTest(cmd=cmd):
                self.assertEqual(self.decide(cmd, is_script=None).action, "deny")
                self.assertEqual(self.decide(cmd, config={}).action, "deny")
                exact = {"review_commands": ["python3 scripts/pr_checks.py --local x"]}
                self.assertEqual(self.decide(cmd, config=exact).action, "deny")

    def test_the_main_session_and_other_agents_are_unaffected(self):
        for agent in (None, "implementer"):
            for cmd in self.ALLOWED + self.DENIED:
                with self.subTest(agent=agent, cmd=cmd):
                    self.assertEqual(self.decide(cmd, agent), self.decide(cmd, agent, {}))

    def test_the_other_whole_line_forms_keep_their_quoting_rules(self):
        # The release notes printer and the wait keep refusing these characters, quoted or
        # not. A line that an entry naming another program allows reads quotes as a script
        # line does (#1798), and still refuses a `$` wherever it stands.
        config = {"review_commands": ["python3 scripts/pr_checks.py --local *",
                                      "node --test *"]}
        for cmd in ('python3 scripts/release_notes.py 1.2.3 --title --description "a (b)"',
                    "node --test 'a; $b'", 'python3 scripts/pr_wait.py 12 "(x)"'):
            with self.subTest(cmd=cmd):
                self.assertEqual(self.decide(cmd, config=config).action, "deny")
        for cmd in ('node --test "a (b)"', "node --test 'a; b'"):
            with self.subTest(cmd=cmd):
                self.assertEqual(self.decide(cmd, config=config).action, "allow")


@unittest.skipUnless(TEMPLATE, "not the template repository")
class TemplateReviewerTitleCheckTest(unittest.TestCase):
    """AC1 and AC3 in this repository: its own `review_commands` entry admits the quoted title,
    and the Reviewer's role definition names the form."""

    def test_the_reviewer_may_run_the_title_check_with_this_config(self):
        import adapter_claude
        config = policy.load_config(ROOT / ".agents" / "config.json")
        predicate = adapter_claude.script_predicate(str(ROOT))
        for cmd in (CHECK + " --title \"fix(scripts): let Reviewers' title check run\"",
                    CHECK + ' --title "fix(x): y" --body-file /tmp/pr_1223.md'):
            with self.subTest(cmd=cmd):
                decision = policy.evaluate(cmd, config, agent="reviewer", is_script=predicate)
                self.assertEqual(decision.action, "allow", decision.reason)

    def test_the_role_definition_names_the_form(self):
        text = (ROOT / ".claude" / "agents" / "reviewer.md").read_text(encoding="utf-8")
        self.assertIn('`python3 scripts/pr_checks.py --local <base> --title "<title>"`', text)


if __name__ == "__main__":
    unittest.main()
