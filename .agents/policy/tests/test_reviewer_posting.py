"""Tests for the reviewer's posting method: each step runs through the command policy.

In Sprint 8 (#169) a reviewer approved but could not post: its brief said to build the verdict in
Python, which the read-only allowlist denies (template ADR 0016). The method that worked is
`mktemp` alone, one `printf '%s\\n' ... > <literal path>`, `gh pr comment <n> --body-file
<literal path>`, and a separate `rm`. These tests run each of those steps through
`.agents/policy/policy.py` as the reviewer, and check that the forms the reviewer must not use
are denied, and that `reviewer.md` and the `agent-delivery` skill name the same method.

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
REVIEWER = REPO_ROOT / ".claude" / "agents" / "reviewer.md"

PATH = "/tmp/tmp.Ab12Cd34Ef"
BODY = ("Findings: none.\n\nREVIEW-VERDICT: APPROVE\n"
        "REVIEWED-HEAD: 0123456789abcdef0123456789abcdef01234567\n")
FILES = {PATH: BODY}

# Each step of the posting method, in order; the reviewer may run every one.
METHOD = (
    "mktemp",
    "mktemp /tmp/review-42-XXXXXX",
    f"printf '%s\\n' 'Findings: none.' '' 'REVIEW-VERDICT: APPROVE' "
    f"'REVIEWED-HEAD: 0123456789abcdef0123456789abcdef01234567' > {PATH}",
    "gh pr checks 42",
    "gh pr view 42 --json headRefOid",
    f"gh pr comment 42 --body-file {PATH}",
    f"rm {PATH}",
)
# Subject lengths are counted with a command the allowlist permits.
SUBJECT_LENGTH = "git log --format=%s origin/feat/sprint-9-upstream..HEAD | wc -L"

# Forms the reviewer must not use, each denied.
DENIED = (
    ("python -c", f"python3 -c \"open('{PATH}', 'w').write('REVIEW-VERDICT: APPROVE')\""),
    ("python heredoc", f"python3 - <<'EOF'\nopen('{PATH}', 'w').write('x')\nEOF"),
    ("awk", "git log --format=%s | awk '{print length($0)}'"),
    ("sed", f"sed -n 1p {PATH}"),
    ("command substitution", "gh pr comment 42 --body-file $(mktemp)"),
    ("written and posted on one line",
     f"printf '%s\\n' 'Findings: none.' > {PATH} && gh pr comment 42 --body-file {PATH}"),
    ("posted and removed on one line", f"gh pr comment 42 --body-file {PATH} && rm {PATH}"),
    ("a variable path", "gh pr comment 42 --body-file \"$BODY\""),
    ("a home path", "gh pr comment 42 --body-file ~/verdict.md"),
)


def flat(text):
    return " ".join(text.split())


def skill_section_3():
    text = skill_text("agent-delivery")
    match = re.search(r"^## 3\. .*?(?=^## |\Z)", text, re.MULTILINE | re.DOTALL)
    if match is None:
        raise AssertionError("agent-delivery has no Section 3")
    return flat(match.group(0))


def decide(command, agent="reviewer"):
    return policy.evaluate(command, {}, agent=agent, read_file=FILES.get, project=None)


class PostingMethodIsAllowedTest(unittest.TestCase):
    def test_each_step_is_allowed_for_the_reviewer(self):
        for command in METHOD + (SUBJECT_LENGTH,):
            with self.subTest(command=command):
                decision = decide(command)
                self.assertEqual(decision.action, "allow", decision.reason)

    def test_the_verdict_post_is_denied_to_the_main_session(self):
        decision = decide(f"gh pr comment 42 --body-file {PATH}", agent=None)
        self.assertEqual(decision.action, "deny")
        self.assertIn("REVIEW-VERDICT", decision.reason)


class OtherFormsAreDeniedTest(unittest.TestCase):
    def test_each_other_form_is_denied_for_the_reviewer(self):
        for name, command in DENIED:
            with self.subTest(form=name):
                self.assertEqual(decide(command).action, "deny")


class DefinitionAndSkillAgreeTest(unittest.TestCase):
    """reviewer.md and agent-delivery Section 3 name the same method; reviewer.md states the
    budget."""

    SHARED = (
        ("mktemp runs on its own", r"[Rr]un `mktemp` on its own"),
        ("one printf to the literal path", r"`printf '%s\\n' .{0,60}> <literal path>`"),
        ("the post names the literal path", r"`gh pr comment <n> --body-file <literal path>`"),
        ("rm names the literal path", r"`rm <literal path>`"),
        ("never Python", r"[Nn]ever Python"),
        ("a denied post is not retried or rephrased", r"do not retry or rephrase"),
        ("the full verdict text goes in the hand-back",
         r"return the verdict text to the Lead in full"),
    )
    REVIEWER_ONLY = (
        ("must-do before if-time", r"[Mm]ust-do .{0,200}before if-time"),
        ("post by turn 45 of 60", r"by turn 45 of 60"),
        ("an unchecked criterion at turn 45 gets CHANGES naming it",
         r"by turn 45 of 60; a criterion still unchecked then is never approved: "
         r"post `CHANGES` naming it"),
        ("checks re-read at posting", r"`gh pr checks <n>` again"),
        ("never approve on a pending or failing check",
         r"[Nn]ever approve (on|while) a (check is )?pending or failing"),
        ("subject lengths with wc -L", r"`git log --format=%s <range> \| wc -L`"),
    )

    def test_both_name_the_posting_method(self):
        texts = {"reviewer.md": flat(REVIEWER.read_text(encoding="utf-8")),
                 "agent-delivery Section 3": skill_section_3()}
        for name, text in texts.items():
            for rule, pattern in self.SHARED:
                with self.subTest(text=name, rule=rule):
                    self.assertRegex(text, pattern)

    def test_reviewer_states_the_budget(self):
        text = flat(REVIEWER.read_text(encoding="utf-8"))
        for rule, pattern in self.REVIEWER_ONLY:
            with self.subTest(rule=rule):
                self.assertRegex(text, pattern)


if __name__ == "__main__":
    unittest.main()
