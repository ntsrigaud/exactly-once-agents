"""Project rules and `exempt()` see a program's global options (#1626, from #1608).

The policy builds the segment its rules match from the command with the program's global
options removed (`docker -H x`, `docker --context y`, `git -C z`; `_strip_globals`), so the
template's rules match `docker stop` or `git push` wherever the options stand. A project's
rules and its `exempt(rule_id, segment, config)` got that same segment, so an exemption written
for the project's own containers also cleared the same command sent to another daemon.

- AC1: a project `Rule` takes a `globals` regex (like `assignments`), matched against the
  global options as written; a rule without it matches as before.
- AC2: `exempt` receives the options as a fourth parameter `globals` when it declares one; an
  `exempt` that does not is not called for a command with global options, so the template
  rule's decision stands (fail closed).
- AC3: the template's rules carry no `globals` field, so their decisions are unchanged.

Run: python3 -m unittest discover -s .agents/policy/tests -p 'test_project_rule_globals.py'
"""
import re
import sys
import types
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import policy  # noqa: E402

# The reported case (#1608): the project's own container, sent to another daemon.
OWN = "docker stop eoa-x"
ELSEWHERE = ("docker -H tcp://10.0.0.5:2375 stop eoa-x",
             "docker --host tcp://10.0.0.5:2375 stop eoa-x",
             "docker --host=tcp://10.0.0.5:2375 stop eoa-x",
             "docker -c prod stop eoa-x",
             "docker --context prod stop eoa-x",
             "docker --config /tmp/other stop eoa-x")


def project(rules=(), exempt=None):
    return types.SimpleNamespace(RULES=tuple(rules), exempt=exempt)


def action(command, proj, agent=None):
    return policy.evaluate(command, {}, project=proj, agent=agent).action


class GlobalsRuleFieldTest(unittest.TestCase):
    """AC1: a project rule's `globals` field matches the global options as written."""

    @staticmethod
    def host_rule():
        # The example of the `Rule` docstring, which a project copies: it must hold.
        example = re.search(r'globals=r"([^"]*)"', policy.Rule.__doc__)
        return policy.Rule("deny", r"\Adocker(?=\s|\Z)", "No other daemon.", "docker-host",
                           globals=example.group(1))

    def test_a_rule_with_globals_matches_docker_options(self):
        proj = project([self.host_rule()])
        for command in ("docker -H tcp://10.0.0.5:2375 ps", "docker --host=tcp://x ps",
                        "docker --context prod ps", "docker -c prod images",
                        "docker --config /tmp/other ps",
                        # Forms docker also accepts: an attached value, a cluster (#1685).
                        "docker -Htcp://10.0.0.5:2375 ps", "docker -cprod ps",
                        "docker -DH tcp://10.0.0.5:2375 ps",
                        # Any other global option too: the example lists none.
                        "docker --debug ps"):
            with self.subTest(command=command):
                self.assertEqual(action(command, proj), "deny")

    def test_a_rule_with_globals_does_not_match_without_them(self):
        proj = project([self.host_rule()])
        for command in ("docker ps", "docker run --context x img", "docker run -H x img"):
            with self.subTest(command=command):
                self.assertEqual(action(command, proj), "allow")

    def test_the_options_are_matched_as_written_with_their_values(self):
        rule = policy.Rule("ask", r"\Adocker(?=\s|\Z)", "Ask for the prod context.",
                           globals=r"--context prod\b")
        proj = project([rule])
        self.assertEqual(action("docker --context prod ps", proj), "ask")
        self.assertEqual(action("docker --context dev ps", proj), "allow")
        host = policy.Rule("deny", r"\Adocker(?=\s|\Z)", "Only the local daemon.",
                           globals=r"tcp://(?!127\.0\.0\.1:)")
        proj = project([host])
        self.assertEqual(action("docker -H tcp://10.0.0.5:2375 ps", proj), "deny")
        self.assertEqual(action("docker -H tcp://127.0.0.1:2375 ps", proj), "allow")

    def test_a_rule_with_globals_matches_git_dash_c(self):
        rule = policy.Rule("ask", r"\Agit\s+log\b", "Ask for another repository's log.",
                           globals=r"(?:\A|\s)-C\s+/srv/")
        proj = project([rule])
        self.assertEqual(action("git -C /srv/other log", proj), "ask")
        self.assertEqual(action("git -C /tmp/mine log", proj), "allow")
        self.assertEqual(action("git log", proj), "allow")

    def test_a_rule_without_globals_matches_as_before(self):
        rule = policy.Rule("ask", r"\Adocker\s+ps\b", "Ask for ps.")
        self.assertIsNone(rule.globals)
        proj = project([rule])
        for command in ("docker ps", "docker -H tcp://x ps", "docker --context prod ps"):
            with self.subTest(command=command):
                self.assertEqual(action(command, proj), "ask")

    def test_globals_and_assignments_both_must_match(self):
        rule = policy.Rule("deny", r"\Adocker(?=\s|\Z)", "r", assignments=r"\ADOCKER_",
                           globals=r"--context")
        proj = project([rule])
        self.assertEqual(action("DOCKER_X=1 docker --context prod ps", proj), "deny")
        self.assertEqual(action("docker --context prod ps", proj), "allow")
        self.assertEqual(action("DOCKER_X=1 docker ps", proj), "allow")

    def test_a_globals_field_that_is_no_regex_is_refused(self):
        for value in (1, ("-H",), "(unclosed"):
            with self.subTest(value=value):
                rule = policy.Rule("deny", r"\Adocker", "r", globals=value)
                with self.assertRaises(ValueError):
                    action("docker ps", project([rule]))


class ExemptGlobalsTest(unittest.TestCase):
    """AC2: `exempt` sees the global options, or is not asked about a command with them."""

    def test_an_exempt_that_declares_globals_receives_them(self):
        calls = []

        def exempt(rule_id, segment, config, globals):
            calls.append((rule_id, segment, globals))
            return rule_id == "container-termination" and segment == OWN and not globals
        proj = project(exempt=exempt)
        self.assertEqual(action(OWN, proj), "allow")
        self.assertIn(("container-termination", OWN, ()), calls)
        calls.clear()
        self.assertEqual(action("docker -H tcp://10.0.0.5:2375 stop eoa-x", proj), "deny")
        self.assertIn(("container-termination", OWN, ("-H", "tcp://10.0.0.5:2375")), calls)

    def test_a_keyword_only_globals_parameter_is_declared_too(self):
        def exempt(rule_id, segment, config, *, globals=()):
            return segment == OWN and globals in ((), ("--context", "dev"))
        proj = project(exempt=exempt)
        self.assertEqual(action(OWN, proj), "allow")
        self.assertEqual(action("docker --context dev stop eoa-x", proj), "allow")
        self.assertEqual(action("docker --context prod stop eoa-x", proj), "deny")

    def test_a_three_parameter_exempt_keeps_working_without_globals(self):
        def exempt(rule_id, segment, config):
            return rule_id == "container-termination" and segment == OWN
        self.assertEqual(action(OWN, project(exempt=exempt)), "allow")
        self.assertEqual(action("docker stop shared-db", project(exempt=exempt)), "deny")

    def test_a_three_parameter_exempt_is_not_called_with_globals(self):
        calls = []

        def exempt(rule_id, segment, config):
            calls.append(segment)
            return True
        proj = project(exempt=exempt)
        for command in ELSEWHERE + ("docker --debug stop eoa-x",):
            for agent in (None, "implementer"):
                with self.subTest(command=command, agent=agent):
                    calls.clear()
                    self.assertEqual(action(command, proj, agent), "deny")
                    self.assertEqual(calls, [])

    def test_one_segment_with_globals_does_not_borrow_another_s_exemption(self):
        def exempt(rule_id, segment, config):
            return segment == OWN
        proj = project(exempt=exempt)
        self.assertEqual(action(f"{OWN} && docker -H tcp://x stop eoa-x", proj), "deny")


class DocumentedExemptTest(unittest.TestCase):
    """AC4: the `exempt()` example of `setup` Section 8 refuses global options it was not
    written for, and clears the project's own container on the local daemon."""

    SECTION = (Path(__file__).resolve().parents[2]
               / "skills" / "setup" / "references" / "8-project-extensions.md")
    HEADING = "#### What project rules and `exempt()` receive"

    def example(self):
        text = self.SECTION.read_text(encoding="utf-8")
        self.assertTrue(self.HEADING in text, f"{self.SECTION.name} lacks {self.HEADING}")
        section = text.split(self.HEADING, 1)[1].split("\n#", 1)[0]
        code = section.split("```python\n", 1)[1].split("```", 1)[0]
        namespace = {}
        exec(code, namespace)
        return namespace["exempt"]

    def test_the_example_clears_only_the_local_daemon(self):
        proj = project(exempt=self.example())
        self.assertEqual(action(OWN, proj), "allow")
        self.assertEqual(action("docker stop shared-db", proj), "deny")
        for command in ELSEWHERE:
            with self.subTest(command=command):
                self.assertEqual(action(command, proj), "deny")


class TemplateRulesUnchangedTest(unittest.TestCase):
    """AC3: the template's rules carry no `globals` field and decide as before."""

    def test_no_template_rule_has_a_globals_field(self):
        self.assertEqual([r.id for r in policy.SHARED_RULES if r.globals is not None], [])

    def test_template_rules_still_match_the_stripped_segment(self):
        for command in (OWN,) + ELSEWHERE:
            with self.subTest(command=command):
                self.assertEqual(action(command, project()), "deny")
        self.assertEqual(action("git -C /tmp/x push origin dev", project()), "ask")


if __name__ == "__main__":
    unittest.main()
