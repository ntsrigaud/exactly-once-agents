"""Tests that the delivery rules state the detached push and the sprint acceptance review (#174).

Twice in Sprint 9 a fix round ran on a detached checkout because another worktree held the
branch; `git push origin <branch>` there pushes the local branch, not the detached commit, so the
PR never gets the fix. The skill names the explicit-ref push, the `ls-remote` check after it,
and the Lead's head check before a review; the role definitions point to it (#586). The Integrator also maps
every acceptance criterion of the sprint to evidence in the sprint PR body before opening it.

Run: python3 -m unittest discover -s .agents/policy/tests -v
"""
import re
import unittest
from pathlib import Path

from skill_text import skill_text

REPO_ROOT = Path(__file__).resolve().parents[3]
SKILLS = REPO_ROOT / ".agents" / "skills"
AGENTS = REPO_ROOT / ".claude" / "agents"
DELIVERY = SKILLS / "agent-delivery" / "SKILL.md"
AGILE = SKILLS / "agile-workflow" / "SKILL.md"
IMPLEMENTER = AGENTS / "implementer.md"
INTEGRATOR = AGENTS / "integrator.md"

DETACHED_PUSH = r"`git push origin HEAD:refs/heads/<branch>`"
LS_REMOTE = r"`git ls-remote origin refs/heads/<branch>`.{0,40}`git rev-parse HEAD`"
HEAD_CHECK = r"`gh pr view <n> --json headRefOid`.{0,60}commit the agent reported"
# The short form a detached push must not use.
BARE_PUSH = r"git push origin HEAD:<branch>"

AC_TABLE = r"AC-to-evidence table"
AC_COLUMNS = r"MET / PARTIAL / NOT MET"
NON_VACUOUS = r"cited test fails without the change"
NOT_MET_BLOCKS = r"NOT MET.{0,40}blocks the sprint PR until a ticket covers it"


def flat(path):
    """A file's words; a skill's `SKILL.md` stands for the whole skill (#583)."""
    text = (skill_text(path.parent.name) if path.name == "SKILL.md"
            else path.read_text(encoding="utf-8"))
    return " ".join(text.split())


class DetachedPushTest(unittest.TestCase):
    def test_the_skill_states_the_detached_push(self):
        text = flat(DELIVERY)
        for pattern in (DETACHED_PUSH, LS_REMOTE, HEAD_CHECK):
            with self.subTest(rule=pattern):
                self.assertRegex(text, pattern)

    def test_the_briefs_point_to_the_detached_push(self):
        # #586: the push and its check live in agent-delivery Section 8; each role points there
        # and keeps reporting the pushed SHA.
        for path in (IMPLEMENTER, INTEGRATOR):
            with self.subTest(file=path.name):
                self.assertRegex(flat(path), r"[Dd]etached[^.]{0,80}push[^.]{0,80}"
                                             r"`agent-delivery` Section 8[^.]{0,80}report")

    def test_no_bare_detached_push_remains(self):
        for path in (DELIVERY, IMPLEMENTER, INTEGRATOR):
            with self.subTest(file=path.name):
                self.assertNotIn(BARE_PUSH, flat(path))


class AcceptanceReviewTest(unittest.TestCase):
    def test_skill_and_integrator_require_the_table(self):
        for path in (DELIVERY, INTEGRATOR):
            text = flat(path)
            for pattern in (AC_TABLE, AC_COLUMNS, NON_VACUOUS, NOT_MET_BLOCKS):
                with self.subTest(file=path.name, rule=pattern):
                    self.assertRegex(text, pattern)


    def test_integrator_collects_the_evidence_itself(self):
        for path in (DELIVERY, INTEGRATOR):
            text = flat(path)
            with self.subTest(file=path.name):
                self.assertRegex(text, r"collect(s)? the evidence (itself|yourself)")
                self.assertRegex(text, r"too large for one session.{0,80}report(s)? to the Lead")
                self.assertRegex(text, r"blocks only the sprint PR.{0,80}changelog PR")
                self.assertNotRegex(text, r"(?i)start one fresh reviewer")


class CriteriaNameArtifactsTest(unittest.TestCase):
    def test_agile_workflow_states_both_rules(self):
        text = flat(AGILE)
        self.assertRegex(text, r"names artifacts that exist")
        self.assertRegex(text, r"conformance check against the primary (spec )?text")


if __name__ == "__main__":
    unittest.main()
