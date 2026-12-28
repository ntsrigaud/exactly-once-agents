"""A verdict post that is itself the re-run of a denied command is recorded void (#1850 AC5).

The recorder reads the Reviewer's transcript when the verdict is posted (verdict_recorder.
redo_void, #1638), but the transcript holds only the commands before the post, and the stop
hook that checks the post itself never runs for a Reviewer launched through
scripts/agent_launch.py (#1793). So the recorder judges the post too, as the next command of
the transcript: a post that re-runs a command the policy denied earlier in the session is
recorded void, naming the denied command and the post, for a launched Reviewer, a spawned Grok
Build Reviewer, and a Claude Code Reviewer subagent alike, and scripts/agent_merge.py refuses
the verdict. A post that follows a deny in its stated form is not void.

Run: python3 -m unittest discover -s .agents/policy/tests -p 'test_verdict_post_redo.py' -v
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import policy  # noqa: E402
# Every evaluation here judges the template's rules, never a project's own file (#1314).
from policy_isolation import setUpModule  # noqa: E402,F401
from test_gate_on_stop_deny_redo import VerdictPostCase, denied, ran  # noqa: E402
from test_verdict_void_grok import AGENT_MERGE, POST, GrokVerdictCase  # noqa: E402

# A post the policy denies without a stated form: the body file is named by a variable.
DENIED = 'gh pr comment 1634 --body-file "$F"'
# A malformed table, denied with the stated form (#1850 AC1).
MALFORMED = ("| Criterion | Result | Evidence |\n|---|---|---|\n| AC1 | MET | x |\n\n"
             "REVIEW-VERDICT: APPROVE\nREVIEWED-HEAD: 7b618491abcd\n")


def reason_of(command, body=None):
    decision = policy.evaluate(command, {}, agent="reviewer", read_file=lambda path: body)
    if decision.action != "deny":
        raise AssertionError(f"{command} is not denied: {decision}")
    return decision.reason


class GrokPostRedoTest(GrokVerdictCase):
    """A launched or spawned Grok Build Reviewer whose verdict post re-runs a denied post."""

    def assert_void(self, record):
        self.assertIn(DENIED, record["void"])
        self.assertIn(POST, record["void"])
        self.assertIn("its record is void", self.void())
        with self.assertRaises(AGENT_MERGE.Refused) as refused:
            self.check_review()
        self.assertIn("re-ran a denied command", str(refused.exception))

    def test_a_launched_reviewers_post_that_reruns_a_denied_post_is_void(self):
        reason = reason_of(DENIED)
        self.assertFalse(policy.names_form(reason), reason)
        self.write(self.own_transcript, denied("t1", DENIED, reason))
        self.post_launched()
        [record] = self.verdicts()
        self.assertEqual(record["agent_id"], "0123456789abcdef")
        self.assert_void(record)

    def test_a_spawned_reviewers_post_that_reruns_a_denied_post_is_void(self):
        self.write(self.sub_transcript, denied("t1", DENIED, reason_of(DENIED)))
        self.post_spawned()
        [record] = self.verdicts()
        self.assert_void(record)

    def test_a_post_after_a_deny_in_its_stated_form_is_not_void(self):
        reason = reason_of(POST, MALFORMED)
        self.assertTrue(policy.names_form(reason), reason)
        for transcript, post in ((self.own_transcript, self.post_launched),
                                 (self.sub_transcript, self.post_spawned)):
            with self.subTest(transcript=transcript.name):
                (self.root / ".git" / policy.VERDICT_RECORD).unlink(missing_ok=True)
                self.write(transcript, denied("t1", POST, reason))
                post()
                [record] = self.verdicts()
                self.assertNotIn("void", record)
                self.assertIsNone(self.void())


class RedoBeforeTheFormTest(VerdictPostCase):
    """A re-run that comes before a deny's stated form still counts: the form excuses only
    the runs after it, so reading the post as the last run excuses no earlier redo."""

    REVIEW = "/tmp/review.md"
    SUBSTITUTED = f'gh pr comment 1634 --body "$(cat {REVIEW})"'

    def test_a_redo_before_the_form_counts_at_the_post_and_at_the_stop(self):
        reason = reason_of(self.SUBSTITUTED)
        self.assertTrue(policy.names_form(reason), reason)
        joined = f"gh pr comment 1634 --body-file {self.REVIEW} && gh pr view 1634"
        self.write_transcript(denied("t1", self.SUBSTITUTED, reason), ran("t2", joined))
        self.assertEqual(self.post().returncode, 0)
        [record] = self.verdicts()
        self.assertIn(joined, record["void"])
        self.write_transcript(denied("t1", self.SUBSTITUTED, reason), ran("t2", joined),
                              ran("t3", self.POST))
        stop = self.stop(agent_type="reviewer")
        self.assertIn("Deny redo", stop.stderr)
        self.assertEqual([found["redo"] for found in self.records("deny_redo")], [joined])


class ClaudePostRedoTest(VerdictPostCase):
    """A Claude Code Reviewer subagent whose verdict post re-runs a denied post."""

    def test_a_subagents_post_that_reruns_a_denied_post_is_void(self):
        self.write_transcript(denied("t1", DENIED, reason_of(DENIED)))
        result = self.post()
        self.assertEqual(result.returncode, 0, result.stderr)
        [record] = self.verdicts()
        self.assertIn(DENIED, record["void"])
        self.assertIn(self.POST, record["void"])

    def test_a_post_on_another_pull_request_is_not_void(self):
        other = 'gh pr comment 1700 --body-file "$F"'
        self.write_transcript(denied("t1", other, reason_of(other)))
        self.assertEqual(self.post().returncode, 0)
        [record] = self.verdicts()
        self.assertNotIn("void", record)


if __name__ == "__main__":
    unittest.main()
