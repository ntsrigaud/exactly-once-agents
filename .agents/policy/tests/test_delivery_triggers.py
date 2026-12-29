"""Regression test for #608: the delivery skills must load before implementation.

A Lead asked to implement an approved plan in `delegated` mode skipped sprint planning because
the descriptions of `agent-delivery` and `agile-workflow` matched only mid-sprint work and PR
review. These tests pin the trigger phrases and the Lead's preflight, so a later edit cannot
drop them silently. The golden-prompt eval of the skill selection is not run here: it is the
opt-in skill-selection eval `tests/eval_skill_triggers.py` (#755, #877), which makes a model call.

Run: python3 -m unittest discover -s .agents/policy/tests -v
"""
import re
import unittest

from skill_text import SKILLS, skill_text

REPO_ROOT = SKILLS.parents[1]
TRIGGERS = {
    "agent-delivery": (
        "delivery_mode is delegated or prototype",
        "implement, ship, or execute a plan or feature",
        "starting or planning a sprint",
    ),
    "agile-workflow": (
        "before implementing an approved plan",
        "decomposing work into tickets",
    ),
}


def description(name):
    text = (SKILLS / name / "SKILL.md").read_text(encoding="utf-8")
    front = text.split("---")[1]
    match = re.search(r"description: >-\n((?:  .*\n)+)", front)
    return " ".join(match.group(1).split())


class DeliveryTriggers(unittest.TestCase):
    def test_descriptions_name_the_kickoff_triggers(self):
        for name, phrases in TRIGGERS.items():
            for phrase in phrases:
                with self.subTest(skill=name, phrase=phrase):
                    self.assertIn(phrase, description(name), f"#608: {name} must trigger on it")

    def test_lead_preflight_is_present(self):
        text = " ".join(skill_text("agent-delivery").split())
        self.assertIn("The Lead's preflight** (#608)", text)
        for phrase in ("reads `delivery_mode`", "exist on the board before any sprint branch or product code",
                       "never stands in for them",
                       "In `delegated` mode, when no open sprint issue covers the work",
                       "with `proposed` and stops until the maintainer removes `proposed`",
                       "In `prototype` mode it creates them within the maintainer's brief",
                       "(no `proposed`, no stop)", "cuts the sprint branch from `proto/<name>`"):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, text)

    def test_prototype_branch_of_the_preflight_has_no_stop(self):
        text = " ".join(skill_text("agent-delivery").split())
        start = text.index("In `prototype` mode it creates them")
        sentence = text[start:text.index("(`agile-workflow` Section 3).", start)]
        self.assertNotIn("stops until", sentence)
        self.assertNotIn("removes `proposed`", sentence)

    def test_agents_md_points_to_the_preflight(self):
        text = " ".join((REPO_ROOT / "AGENTS.md").read_text(encoding="utf-8").split())
        self.assertIn("preflight of `agent-delivery` Section 1", text)


if __name__ == "__main__":
    unittest.main()
