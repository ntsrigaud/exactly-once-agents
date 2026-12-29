"""Tests for the review protocol: what the reviewer, implementer, and integrator definitions in
`.claude/agents/` and the `agent-delivery` skill state about re-reviews, CI, findings, verdict
files, and the sprint changelog.

Sprint 6 showed where reviews cost time or missed things: re-reviews without a measured delta,
verdict drafts left in reviewer worktrees, approvals while CI still ran on the head, hardening
ideas posted as findings, and a sprint changelog copied from PR bodies that fix rounds had made
stale. Each rule below closes one of those gaps; these tests keep the skill and the role
definitions stating them.

Run: python3 -m unittest discover -s .agents/policy/tests -v
"""
import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import policy  # noqa: E402
from skill_text import skill_text  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[3]
AGENTS_DIR = REPO_ROOT / ".claude" / "agents"

# Reviewer rules: (name, pattern) matched against whitespace-collapsed text.
REVIEWER_RULES = (
    ("re-review starts from review_delta.py",
     r"review_delta\.py <n> --since <REVIEWED-HEAD>`"),
    ("the reviewer runs the base branch's copy of the helper, never the PR's",
     r"the base branch's copy of `scripts/review_delta\.py`.{0,40}never the PR's"),
    ("the copy comes from the base with git show", r"`git show origin/<base>:<path>`"),
    ("the copy includes scripts/lib/__init__.py", r"`scripts/lib/__init__\.py`"),
    ("the copy includes scripts/lib/patch_identity.py", r"`scripts/lib/patch_identity\.py`"),
    ("the copy keeps the lib/ layout outside the worktree",
     r"outside the worktree, keeping the `lib/` layout"),
    ("no base copy, or a PR changing the helper, means a full review said in the verdict",
     r"([Ww]hen the base has no copy, or the PR changes any of those three files, review the "
     r"whole PR and say so in the verdict|`agent-delivery` Section 3.{0,120}say so in the verdict)"),
    ("mktemp runs on its own", r"[Rr]un `mktemp` on its own"),
    ("the literal path mktemp prints is used", r"the literal path it prints"),
    ("never a variable, ~, or $HOME in the path",
     r"never a shell variable, `~`, or `\$HOME` in the path"),
    ("never stdin or a command substitution for the body",
     r"never stdin or `\$\(\.\.\.\)` for the body"),
    ("the delta is reviewed unless it is a rewrite", r"unless it says `rewrite`"),
    ("CI is checked on the exact head", r"`gh pr checks <n>`"),
    ("no approval while a check is pending or failing",
     r"[Nn]ever approve while a check is pending or failing"),
    # #1849 AC1: a finding is tagged with its kind and severity, so a blocking one is a problem
    # the Reviewer can show and only it (or a failed check) makes the verdict CHANGES.
    ("a blocking finding is one you can show",
     r"blocking\W{0,2} finding (is a problem )?you can show"),
    ("only a blocking finding makes CHANGES",
     r"Only a blocking finding.{0,40}makes (the verdict|it) `CHANGES`"),
    ("the verdict file has a unique name outside the worktree",
     r"under a unique name outside the worktree"),
    ("the verdict file is deleted after posting", r"delete it after posting"),
    # The policy denies a body file that another command on the same line also uses (#152).
    ("the rm is a separate command after the post",
     r"`rm` .{0,40}as a separate command after the post"),
    ("why the rm cannot share the post's line",
     r"denies a body file that another command on the same line also uses"),
    ("a denied post returns the verdict text to the Lead",
     r"return the verdict text to the Lead"),
)
LEAD_RESTARTS_REVIEWER = r"ends without posting a verdict, the Lead starts a new Reviewer"
# The section of the sprint changelog, the Integrator's and the Lead's (#1854).
CLOSING = 14
FIX_ROUND_CHANGELOG = r"updates the PR's `## Changelog` section to the final behaviour"
INTEGRATOR_RULES = (
    ("entries come from the merged code", r"from the merged code"),
    ("entries are checked against the ticket's final diff",
     r"against the final diff of the ticket"),
)


def flat(text):
    """`text` with every run of whitespace collapsed to one space."""
    return " ".join(text.split())


def skill_section(number):
    """The flattened text of `## <number>.` in the agent-delivery skill, up to the next `## `."""
    text = skill_text("agent-delivery")
    match = re.search(rf"^## {number}\. .*?(?=^## |\Z)", text, re.MULTILINE | re.DOTALL)
    if match is None:
        raise AssertionError(f"agent-delivery has no Section {number}")
    return flat(match.group(0))


def definition(name):
    return flat((AGENTS_DIR / f"{name}.md").read_text(encoding="utf-8"))


def body_file_paths(text):
    """Every path a `--body-file` in `text` names."""
    return re.findall(r"--body-file[ =](\S+?)`", text)


class PostedPathsAreLiteralTest(unittest.TestCase):
    """The command policy reads the --body-file it sees: a variable, `~`, or stdin hides the
    verdict from the record (template ADR 0014)."""

    def texts(self):
        texts = {"agent-delivery": flat(skill_text("agent-delivery"))}
        if AGENTS_DIR.is_dir():
            texts["reviewer"] = definition("reviewer")
        return texts

    def test_no_body_file_names_a_variable_home_or_stdin(self):
        for name, text in self.texts().items():
            for path in body_file_paths(text):
                with self.subTest(text=name, path=path):
                    self.assertNotRegex(path, r"^[\"']|\$|~|^-$")

    def test_no_mktemp_runs_inside_a_command_substitution(self):
        for name, text in self.texts().items():
            with self.subTest(text=name):
                self.assertNotRegex(text, r"\$\(\s*mktemp")


class SkillStatesTheReviewProtocolTest(unittest.TestCase):
    def test_section_3_states_every_reviewer_rule(self):
        text = skill_section(3)
        for rule, pattern in REVIEWER_RULES:
            if rule in METHOD_HOME:
                continue
            with self.subTest(rule=rule):
                self.assertRegex(text, pattern)

    def test_section_3_points_to_the_posting_method_instead_of_restating_it(self):
        # #1854: the verdict-posting method has one home, the Reviewer's role definition.
        text = skill_section(3)
        self.assertIn("its role definition, Budget and Posting the Verdict", text)
        for rule in METHOD_HOME:
            with self.subTest(rule=rule):
                self.assertNotRegex(text, dict(REVIEWER_RULES)[rule])

    def test_section_3_has_the_lead_restart_a_reviewer_without_a_verdict(self):
        self.assertRegex(skill_section(3), LEAD_RESTARTS_REVIEWER)

    def test_a_fix_round_updates_the_changelog_section(self):
        # #1854: the sprint changelog moved from Section 2 to Section 14.
        for number in (CLOSING, 3):
            with self.subTest(section=number):
                self.assertRegex(skill_section(number), FIX_ROUND_CHANGELOG)

    def test_the_integrator_writes_entries_from_the_merged_code(self):
        text = skill_section(CLOSING)
        for rule, pattern in INTEGRATOR_RULES:
            with self.subTest(rule=rule):
                self.assertRegex(text, pattern)


# The posting method, stated in the Reviewer's role definition only, Section 3 pointing to it
# (#1854).
METHOD_HOME = ("mktemp runs on its own", "the literal path mktemp prints is used",
               "never a variable, ~, or $HOME in the path",
               "never stdin or a command substitution for the body",
               "the verdict file has a unique name outside the worktree",
               "the verdict file is deleted after posting")


# Rules Section 3 states in full and reviewer.md points to (#586).
SECTION_3_HOME = ("the rm is a separate command after the post",
                  "why the rm cannot share the post's line")


@unittest.skipUnless(AGENTS_DIR.is_dir(), "project has no .claude/agents directory")
class DefinitionsStateTheReviewProtocolTest(unittest.TestCase):
    def test_the_reviewer_states_every_reviewer_rule(self):
        text = definition("reviewer")
        for rule, pattern in REVIEWER_RULES:
            if rule in SECTION_3_HOME:
                continue
            with self.subTest(rule=rule):
                self.assertRegex(text, pattern)

    def test_the_reviewer_points_to_the_home_of_the_separate_rm(self):
        # #586: the reason the rm cannot share the post's line lives in Section 3 step 2 only.
        text = definition("reviewer")
        self.assertRegex(text, r"`rm <literal path>`.{0,160}own command, never on the line that "
                               r"posts \(`agent-delivery` Section 3, step 2\)")
        for rule in SECTION_3_HOME:
            with self.subTest(rule=rule):
                self.assertNotRegex(text, dict(REVIEWER_RULES)[rule])

    def test_the_documented_post_records_a_verdict(self):
        # The policy hook reads the --body-file it sees on the command line; a shell variable
        # there is never read, so the verdict would not be recorded and never merge.
        text = definition("reviewer")
        examples = re.findall(r"`(mktemp [^`]+)` prints `([^`]+)`.{0,200}?`(gh pr comment <n> "
                              r"--body-file [^`]+)`", text)
        self.assertTrue(examples, "reviewer.md shows no mktemp-then-post example")
        verdict = "Findings: none.\n\nREVIEW-VERDICT: APPROVE\nREVIEWED-HEAD: " + "a" * 40
        for _mktemp, printed, post in examples:
            command = post.replace("<n>", "149")
            records = policy.verdict_records(
                command, read_file=lambda path, p=printed: verdict if path == p else None)
            self.assertEqual(records, [("APPROVE", "a" * 40)], command)

    def test_the_reviewer_no_longer_writes_the_verdict_in_its_worktree(self):
        self.assertNotIn("Write the verdict to a file in your worktree", definition("reviewer"))

    def test_the_implementer_updates_the_changelog_in_a_fix_round(self):
        self.assertRegex(definition("implementer"), FIX_ROUND_CHANGELOG)

    def test_the_integrator_writes_entries_from_the_merged_code(self):
        text = definition("integrator")
        for rule, pattern in INTEGRATOR_RULES:
            with self.subTest(rule=rule):
                self.assertRegex(text, pattern)


if __name__ == "__main__":
    unittest.main()
