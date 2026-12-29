"""Tests that the release-issue and milestone rules are stated where the skills keep them.

The release issue rule has one home, `agile-workflow` Section 7 (split from Section 3, #1737), and `git-orchestration` Section 6
points to it (#586).

A milestone may hold several sprints, and a sprint does not imply a version bump: the release
comes when the milestone is done (#142). The release issue is the last ticket of the milestone's
sprint that closes it, and only when the maintainer approves the release (#139, clarified on
2026-10-18, #158). After a sprint with a branch, merging the sprint PR closes
every open ticket, so the release issue is created and linked under that sprint once its PR has
merged; the release (its pushed tag, or a published release) closes it with the milestone. Milestones are named
`M<nn> <Description> (vX.Y.Z)` (#126), the number zero-padded to two digits so titles sort in
release order (#271, template ADR 0019). A production defect that cannot wait for the next
release takes the hotfix lane into `main`, with an immediate back-merge into `dev` (#441,
template ADR 0043).

Run: python3 -m unittest discover -s .agents/policy/tests -v
"""
import unittest
from pathlib import Path

from skill_text import skill_text

REPO_ROOT = Path(__file__).resolve().parents[3]
SKILLS = REPO_ROOT / ".agents" / "skills"
FILES = ("agile-workflow", "git-orchestration")
SEVERAL_SPRINTS = "A milestone may hold several sprints"
NO_BUMP = "a sprint does not imply a version bump"
APPROVAL = "only when the maintainer approves releasing the milestone"
CLOSING_SPRINT = "the last ticket of the sprint that closes the milestone"
NO_RELEASE_ELSEWHERE = "no release issue and no version bump"
EVERY_CASE = "in every case"
AFTER_MERGE = "create it and link it under that sprint once its sprint PR has merged"
CLOSES = "`Closes #<issue>`"
REFS = "`Refs #<issue>`"
NO_AUTO_CLOSE = "which does not close it by itself"
SYNC_AND_RELEASE = "marks it Integrated when that PR merges"
RELEASE_CLOSES = ("the release (its pushed tag, or a published release) closes it "
                  "with the milestone (`--close-merged`)")
# The rule of #133 that the release issue sits outside a sprint is gone.
REPLACED = ("without a sprint parent", "outside a sprint", "except the release issue",
            "The one exception",
            # Before #142, every sprint ended with a release issue.
            "the last ticket of its sprint")
MILESTONE_FILES = ("agile-workflow", "setup")
MILESTONE_NAME = "`M<nn> <Description> (vX.Y.Z)`"
UNPADDED = "`M<n> <Description> (vX.Y.Z)`"
PADDED_EXAMPLE = "`M01`"
VERSION_FIRST = "`vX.Y.Z: <description>`"
# The hotfix lane (#441, template ADR 0043): the sentences each skill must keep.
HOTFIX_BRANCH = "`hotfix/X.Y.Z+1-<slug>`"
HOTFIX_SECTION = "`## [X.Y.Z+1]`"
# A hotfix milestone takes no `M<nn>` (#613, template ADRs 0019 and 0043 amended 2026-11-09).
HOTFIX_MILESTONE = "`Hotfix vX.Y.Z+1 — <summary>`"
OLD_HOTFIX_MILESTONE = "M<nn> — Hotfix <summary>"
HOTFIX_ONE_OPEN = "at most one hotfix is open at a time"
HOTFIX_BACK_MERGE = "a PR from `main` into `dev`"
CATCH_UP_MERGE = "the maintainer merges the catch-up PRs"
CATCH_UP_REFS = "catch-up PR body carries `Refs #<back-merge issue>`"
HOTFIX_RULES = {
    "git-orchestration": (
        HOTFIX_BRANCH, HOTFIX_SECTION, HOTFIX_MILESTONE, HOTFIX_ONE_OPEN, HOTFIX_BACK_MERGE,
        "from the release tag `vX.Y.Z` on `main`",
        "only the maintainer merges it",
        "`### Highlights` block",
        "every open sprint branch takes the fix from `dev`",
        "never on `main` itself",
        "for urgent fixes that can ship with the next release",
        "PR Hygiene fails a hotfix PR whose base is not `main`",
        "the sync tracks it (#443)",
        "template ADR 0043",
        CATCH_UP_MERGE, CATCH_UP_REFS,
    ),
    "agile-workflow": (
        HOTFIX_BRANCH, HOTFIX_SECTION, HOTFIX_MILESTONE, HOTFIX_ONE_OPEN, HOTFIX_BACK_MERGE,
        "the `hotfix` label",
        "a saved \"Hotfixes\" view",
        "Definition of Done for a Hotfix Release",
        "a note on the next sprint review",
        "template ADR 0043",
        CATCH_UP_MERGE, CATCH_UP_REFS,
    ),
    "agent-delivery": (
        HOTFIX_BRANCH,
        "only the maintainer merges it",
        "template ADR 0043",
        CATCH_UP_MERGE,
    ),
}


def text(name):
    return " ".join(skill_text(name).split())


class ReleaseIssueRuleTest(unittest.TestCase):
    def test_agile_workflow_states_the_rule(self):
        body = text("agile-workflow")
        for needle in (SEVERAL_SPRINTS, NO_BUMP, APPROVAL, CLOSING_SPRINT,
                       NO_RELEASE_ELSEWHERE, AFTER_MERGE, CLOSES, REFS,
                       NO_AUTO_CLOSE, SYNC_AND_RELEASE, RELEASE_CLOSES):
            with self.subTest(needle=needle):
                self.assertIn(needle, body)

    def test_the_release_lifecycle_points_to_the_rule(self):
        # #586: the release issue rule has one home, agile-workflow Section 7 (#1737).
        body = text("git-orchestration")
        for needle in (SEVERAL_SPRINTS, NO_BUMP, "`agile-workflow` Section 7, Release issue"):
            with self.subTest(needle=needle):
                self.assertIn(needle, body)
        for needle in (NO_AUTO_CLOSE, AFTER_MERGE):
            with self.subTest(needle=needle):
                self.assertNotIn(needle, body)

    def test_no_skill_makes_the_release_issue_unconditional(self):
        for name in FILES:
            with self.subTest(skill=name):
                self.assertNotIn(EVERY_CASE, text(name))

    def test_no_skill_keeps_the_release_issue_outside_a_sprint(self):
        for name in FILES:
            body = text(name)
            for needle in REPLACED:
                with self.subTest(skill=name, needle=needle):
                    self.assertNotIn(needle, body)


class MilestoneNameRuleTest(unittest.TestCase):
    def test_skills_describe_only_the_m_numbered_name(self):
        for name in MILESTONE_FILES:
            body = text(name)
            with self.subTest(skill=name):
                self.assertIn(MILESTONE_NAME, body)
                self.assertIn(PADDED_EXAMPLE, body)
                self.assertNotIn(UNPADDED, body)
                self.assertNotIn(VERSION_FIRST, body)


class HotfixLaneRuleTest(unittest.TestCase):
    def test_each_skill_states_the_hotfix_lane(self):
        for name, needles in HOTFIX_RULES.items():
            body = text(name)
            for needle in needles:
                with self.subTest(skill=name, needle=needle):
                    self.assertIn(needle, body)

    def test_the_back_merge_is_never_deferred(self):
        for name in HOTFIX_RULES:
            body = text(name)
            for needle in ("back-merge at the next sprint", "update `dev` if needed"):
                with self.subTest(skill=name, needle=needle):
                    self.assertNotIn(needle, body)


# The hotfix trigger is a check (#612): the tag decides the lane of a release candidate's defect.
TRIGGER_RULES = {
    "git-orchestration": (
        "A defect found while verifying a release candidate",
        "it reproduces on the tag",
        "it does not reproduce there",
        "`## Reproduces on vX.Y.Z`",
        "python3 scripts/sprint_issues.py --apply <sprint issue> <ticket>",
        "never opens a new sprint branch",
        "`Release Base` row",
    ),
    "agent-delivery": (
        "`## Reproduces on vX.Y.Z`",
        "git switch --detach vX.Y.Z",
    ),
}
ADR_0043 = REPO_ROOT / ".agents" / "decisions" / "0043-hotfix-lane-into-main.md"


class HotfixTriggerRuleTest(unittest.TestCase):
    def test_each_skill_states_the_trigger_check(self):
        for name, needles in TRIGGER_RULES.items():
            body = text(name)
            for needle in needles:
                with self.subTest(skill=name, needle=needle):
                    self.assertIn(needle, body)

    def test_adr_0043_carries_the_amendment(self):
        adr = ADR_0043.read_text(encoding="utf-8")
        self.assertIn("**Amended**: 2026-11-09 (issue #612)", adr)
        self.assertIn("## Amendment: The Hotfix Trigger Is a Check (2026-11-09, issue #612)", adr)
        body = " ".join(adr.split())
        for needle in ("`## Reproduces on vX.Y.Z`", "pressing-issue protocol", "`Release Base`"):
            with self.subTest(needle=needle):
                self.assertIn(needle, body)


# A hotfix consumes no planned milestone number (#613).
ADR_0019 = REPO_ROOT / ".agents" / "decisions" / "0019-zero-padded-milestone-numbers.md"
NUMBERING_RULES = {
    "git-orchestration": (
        "consumes no planned milestone number",
        "the next planned milestone keeps the next number",
        "`Class of service` to `Expedite`",
        "`X.Y.Z.1` after `vX.Y.Z`",
        "the maintainer re-runs PR Hygiene on that release PR",
        "`base.sha`",
    ),
    "agile-workflow": (
        "consumes no planned milestone number",
        "the next planned milestone keeps the next number",
        "`Class of service`",
        "`Expedite`",
        "a hotfix milestone takes no number",
        "`X.Y.Z.N`",
    ),
}


class HotfixMilestoneNumberRuleTest(unittest.TestCase):
    def test_each_skill_keeps_the_hotfix_out_of_the_numbering(self):
        for name, needles in NUMBERING_RULES.items():
            body = text(name)
            for needle in needles:
                with self.subTest(skill=name, needle=needle):
                    self.assertIn(needle, body)

    def test_no_skill_numbers_a_hotfix_milestone(self):
        for name in (*HOTFIX_RULES, "setup"):
            with self.subTest(skill=name):
                self.assertNotIn(OLD_HOTFIX_MILESTONE, text(name))
                self.assertNotIn("<summary> (M<nn>)", text(name))

    def test_adrs_0019_and_0043_carry_the_amendment(self):
        heading = "## Amendment: Hotfix Milestones Take No Number (2026-11-09, issue #613)"
        for path in (ADR_0019, ADR_0043):
            adr = path.read_text(encoding="utf-8")
            with self.subTest(adr=path.name):
                self.assertIn("**Amended**: 2026-11-09 (issue #613)", adr)
                self.assertIn(heading, adr)
                body = " ".join(adr.split())
                self.assertIn("`Hotfix vX.Y.Z+1 — <summary>`", body)
        body = " ".join(ADR_0043.read_text(encoding="utf-8").split())
        for needle in ("| No milestone for a hotfix", "`Class of service`", "`X.Y.Z.N`"):
            with self.subTest(needle=needle):
                self.assertIn(needle, body)


if __name__ == "__main__":
    unittest.main()
