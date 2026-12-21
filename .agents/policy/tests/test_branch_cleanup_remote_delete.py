"""Tests that the branch cleanup step does not tell agents to delete remote branches unprompted.

A push that deletes a remote ref is a maintainer-confirmed action (template ADR 0046), so the
git-orchestration cleanup step proposes the leased command and points to `agent-delivery`
Section 9, One cleanup path, for who runs it: under `per_pr`, the Lead from the main session,
whose ask prompt is the maintainer's confirmation, and never a subagent.

Run: python3 -m unittest discover -s .agents/policy/tests -v
"""
import unittest

from skill_text import skill_text


def cleanup_section():
    text = skill_text("git-orchestration")
    start = text.index("**Branch Cleanup After Merge**")
    return text[start:text.index("#### Hotfix Lane", start)]


class BranchCleanupRemoteDeleteTest(unittest.TestCase):
    def test_no_bash_block_deletes_a_remote_branch(self):
        blocks = cleanup_section().split("```")[1::2]
        self.assertTrue(blocks)
        for block in blocks:
            self.assertNotIn("--delete", block)

    def test_remote_delete_is_maintainer_confirmed(self):
        section = cleanup_section()
        self.assertIn("template ADR 0046", section)
        self.assertIn("maintainer-confirmed", section)
        self.assertIn("No agent runs it unprompted", section)


if __name__ == "__main__":
    unittest.main()
