"""Tests that `agent-delivery` Section 11 states the sprint-tip rules (#142), split from
Section 7 (#1673), and that Section 7 keeps the sync before each dispatch.

CI runs the gate on every push to a sprint branch, so a tip that two separately green tickets
broke shows red. The skill says what happens then: the tip is fixed or reverted before the next
ticket merges, and a revert PR may merge while it is red, so the fix never deadlocks. The Lead
also fast-forwards its sprint branch before each dispatch, so no Implementer starts stale.

Run: python3 -m unittest discover -s .agents/policy/tests -v
"""
import re
import unittest

from skill_text import skill_text


RED_TIP = (r"[Aa] red sprint tip \(the gate failing on the latest push to the sprint branch\) "
           r"is fixed or reverted before the next ticket PR merges")
REVERT_EXCEPTION = r"a revert PR may merge while the tip is red"
SYNC_BEFORE_DISPATCH = (r"[Bb]efore it dispatches each ticket, the Lead runs "
                        r"`python3 scripts/sprint_sync\.py`")


def section(number):
    """The text of `## <number>.` in the skill, whitespace collapsed, up to the next `## `."""
    text = skill_text("agent-delivery")
    match = re.search(rf"^## {number}\. .*?(?=^## |\Z)", text, re.MULTILINE | re.DOTALL)
    if match is None:
        raise AssertionError(f"agent-delivery has no Section {number}")
    return " ".join(match.group(0).split())


def step(number, item):
    """Item `item` of the numbered list in Section `number`, whitespace collapsed."""
    text = section(number)
    match = re.search(rf"(?:^| ){item}\. \*\*.*?(?= {item + 1}\. \*\*|\Z)", text)
    if match is None:
        raise AssertionError(f"agent-delivery Section {number} has no step {item}")
    return match.group(0)


class SprintTipRuleTest(unittest.TestCase):
    def test_section_11_states_the_red_tip_rule(self):
        self.assertRegex(section(11), RED_TIP)

    def test_a_revert_may_merge_while_the_tip_is_red(self):
        self.assertRegex(section(11), REVERT_EXCEPTION)

    def test_the_lead_syncs_the_sprint_branch_before_each_dispatch(self):
        self.assertRegex(step(7, 1), SYNC_BEFORE_DISPATCH)


if __name__ == "__main__":
    unittest.main()
