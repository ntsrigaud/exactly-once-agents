"""Tests for scripts/lib/verdicts.py, the one reader of review verdicts (#1158).

`scripts/flow_metrics.py` and `scripts/agent_merge.py` read the same `REVIEW-VERDICT:` and
`REVIEWED-HEAD:` lines and the same criterion table through it, so the CHANGES rounds the flow
metrics report are the rounds the merge helper enforced.

Run: python3 -m unittest discover -s .agents/policy/tests -p 'test_verdicts.py' -v
"""
import re
import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO_ROOT / "scripts"))

from lib import verdicts  # noqa: E402
from lib.verdicts import COMMENT, REVIEW, Verdict  # noqa: E402

HEAD = "0123456789abcdef0123456789abcdef01234567"


def body(word, head=HEAD):
    lines = ["Findings.", "", f"REVIEW-VERDICT: {word}"]
    if head is not None:
        lines.append(f"REVIEWED-HEAD: {head}")
    return "\n".join(lines) + "\n"


def at(hour):
    return f"2026-01-01T{hour:02d}:00:00Z"


class ParseTest(unittest.TestCase):
    def test_a_verdict_line_and_its_head(self):
        self.assertEqual(verdicts.parse(body("APPROVE")), Verdict("APPROVE", HEAD))
        self.assertEqual(verdicts.parse(body("CHANGES", HEAD[:12])), Verdict("CHANGES", HEAD[:12]))

    def test_a_verdict_without_a_head_line_has_no_head(self):
        self.assertEqual(verdicts.parse(body("CHANGES", None)), Verdict("CHANGES", None))

    def test_a_body_without_a_verdict_line_is_no_verdict(self):
        for text in ("", "Looks good.", "MAINTAINER-VERDICT: APPROVE\nREVIEWED-HEAD: " + HEAD,
                     "  REVIEW-VERDICT: APPROVE", "Say REVIEW-VERDICT: APPROVE here"):
            with self.subTest(text=text):
                self.assertIsNone(verdicts.parse(text))

    def test_an_unknown_word_is_a_verdict_that_never_approves_and_is_no_round(self):
        # AC3: `REVIEW-VERDICT: MAYBE` is read as the verdict MAYBE, as the policy hook records
        # it: never an approval, and not a CHANGES round.
        maybe = verdicts.parse(body("MAYBE"))
        self.assertEqual(maybe, Verdict("MAYBE", HEAD))
        self.assertFalse(verdicts.approves(maybe))
        self.assertEqual(verdicts.changes_rounds([(at(1), COMMENT, body("MAYBE"))]), 0)
        self.assertTrue(verdicts.approves(verdicts.parse(body("APPROVE"))))
        self.assertFalse(verdicts.approves(verdicts.parse(body("APPROVE", None))))
        self.assertFalse(verdicts.approves(verdicts.parse(body("CHANGES"))))


class DistinctTest(unittest.TestCase):
    def test_a_verdict_posted_as_a_comment_and_as_a_review_counts_once(self):
        # AC2: the same verdict on the same head, once as a comment and once as a PR review.
        for first, second in ((COMMENT, REVIEW), (REVIEW, COMMENT)):
            with self.subTest(first=first):
                posts = [(at(1), first, body("CHANGES")), (at(2), second, body("CHANGES"))]
                self.assertEqual(verdicts.distinct(posts),
                                 [(at(1), first, Verdict("CHANGES", HEAD))])
                self.assertEqual(verdicts.changes_rounds(posts), 1)

    def test_the_same_post_pairs_after_line_ending_and_trailing_space_changes(self):
        # A pair is one post: equal bodies once `\r\n` is `\n`, each line loses its trailing
        # whitespace, and the body loses its leading and trailing blank lines.
        crlf = "\n\n" + body("CHANGES").replace("\n", "  \r\n") + "\n"
        posts = [(at(1), COMMENT, body("CHANGES")), (at(2), REVIEW, crlf)]
        self.assertEqual(verdicts.changes_rounds(posts), 1)

    def test_a_comment_and_a_review_with_other_bodies_are_two_rounds(self):
        # Two Reviewers re-reviewing one head, one by comment and one by PR review, with other
        # findings: two posts, so two rounds, as on the base (#1484 review round 1).
        other = body("CHANGES").replace("Findings.", "Other findings.")
        short = body("CHANGES", HEAD[:12])
        for first, second in ((body("CHANGES"), other), (other, body("CHANGES")),
                              (short, body("CHANGES"))):
            for kinds in ((COMMENT, REVIEW), (REVIEW, COMMENT)):
                with self.subTest(first=first, second=second, kinds=kinds):
                    posts = [(at(1), kinds[0], first), (at(2), kinds[1], second)]
                    self.assertEqual(verdicts.changes_rounds(posts), 2)

    def test_two_comments_or_two_reviews_are_two_rounds(self):
        # A re-review of the same head (after a disproof) is a round of its own.
        for kind in (COMMENT, REVIEW):
            with self.subTest(kind=kind):
                posts = [(at(1), kind, body("CHANGES")), (at(2), kind, body("CHANGES"))]
                self.assertEqual(verdicts.changes_rounds(posts), 2)

    def test_a_pair_takes_one_post_of_each_kind(self):
        posts = [(at(1), COMMENT, body("CHANGES")), (at(2), REVIEW, body("CHANGES")),
                 (at(3), COMMENT, body("CHANGES"))]
        self.assertEqual(verdicts.changes_rounds(posts), 2)

    def test_other_heads_words_or_no_head_count_apart(self):
        for first, second in ((body("CHANGES"), body("CHANGES", "f" * 40)),
                              (body("CHANGES"), body("APPROVE")),
                              (body("CHANGES", None), body("CHANGES", None))):
            with self.subTest(first=first, second=second):
                posts = [(at(1), COMMENT, first), (at(2), REVIEW, second)]
                self.assertEqual(len(verdicts.distinct(posts)), 2)

    def test_posts_without_a_verdict_are_dropped(self):
        posts = [(at(1), COMMENT, "Thanks."), (at(2), REVIEW, body("APPROVE"))]
        self.assertEqual(verdicts.distinct(posts), [(at(2), REVIEW, Verdict("APPROVE", HEAD))])


class TableTest(unittest.TestCase):
    def test_the_table_answers_each_id_and_story(self):
        text = ("AC1: MET - a test\n- AC2: PARTIAL (half)\nSTORY: MET\n"
                "    AC3: MET\n```\nAC4: MET\n```\n")
        self.assertEqual(verdicts.table_answers(text),
                         {"AC1": ["MET"], "AC2": ["PARTIAL"], "STORY": ["MET"]})

    def test_an_indented_short_answer_still_counts(self):
        self.assertEqual(verdicts.table_answers("    AC1: NOT MET\n"), {"AC1": ["NOT MET"]})


class HiddenMetTest(unittest.TestCase):
    """#1505: a `MET` answer GitHub hides or shows only as code never counts."""

    HIDDEN = {
        "a fence inside an HTML comment": "<!--\n```\nAC2: MET\n```\n-->\n",
        "an HTML comment": "<!--\nAC2: MET\n-->\n",
        "an HTML comment opened after text": "See <!--\nAC2: MET\n-->\n",
        "a closed fence indented two spaces": "  ```\nAC2: MET\n  ```\n",
        "a closed fence indented three spaces": "   ~~~\nAC2: MET\n   ~~~\n",
        "an unclosed fence": "```\nAC2: MET\n",
        "an HTML block": "<details>\nAC2: MET\n</details>\n",
        "a fence a list item may end": "- x\n  ```\ny\n  ```\nAC2: MET\n",
        "a fence in a quote": "> ```\n> ```\nAC2: MET\n",
        "a comment inside an HTML block": "<div>\n<!--\n\nAC2: MET\n\n-->\n",
    }

    def test_a_met_answer_github_hides_does_not_count(self):
        for name, hidden in self.HIDDEN.items():
            with self.subTest(form=name):
                body = f"AC1: MET - a test\n\n{hidden}"
                self.assertEqual(verdicts.table_answers(body), {"AC1": ["MET"]})

    def test_a_short_answer_github_hides_still_counts(self):
        for name, hidden in self.HIDDEN.items():
            with self.subTest(form=name):
                body = hidden.replace("AC2: MET", "AC2: NOT MET")
                self.assertEqual(verdicts.table_answers(body), {"AC2": ["NOT MET"]})

    def test_a_met_answer_after_a_closed_comment_or_fence_counts(self):
        body = ("<!-- a note -->\n<!--\nx\n-->\n```\ncode\n```\n- run:\n  ~~~\n  cmd\n  ~~~\n"
                "<details>\nx\n\nAC1: MET - a test\n")
        self.assertEqual(verdicts.table_answers(body), {"AC1": ["MET"]})


class OneParserTest(unittest.TestCase):
    """AC1: both scripts read verdicts through the library and keep no verdict regex."""

    OWN = re.compile(r"^(?:VERDICT|REVIEWED_HEAD|TABLE_LINE|SHORT_LINE)\s*=|REVIEW-VERDICT:\\s|"
                     r"REVIEWED-HEAD:\\s", re.MULTILINE)

    def test_flow_metrics_and_the_merge_helper_import_the_library(self):
        for name in ("flow_metrics.py", "agent_merge.py"):
            with self.subTest(script=name):
                text = (REPO_ROOT / "scripts" / name).read_text(encoding="utf-8")
                self.assertRegex(text, r"(?m)^from lib\.verdicts import ")
                self.assertEqual(self.OWN.findall(text), [])


if __name__ == "__main__":
    unittest.main()
