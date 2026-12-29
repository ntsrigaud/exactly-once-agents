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
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO_ROOT / "scripts"))

from lib import verdicts  # noqa: E402
from lib.fences import strict_lines  # noqa: E402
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


def body_only(word="CHANGES", head=HEAD, scope="REVIEW-SCOPE: body"):
    """A verdict on the PR body alone (#1790): the `REVIEW-SCOPE: body` line above it."""
    return f"1. Fix the PR body.\n\n{scope}\nREVIEW-VERDICT: {word}\nREVIEWED-HEAD: {head}\n"


class BodyOnlyRoundTest(unittest.TestCase):
    """#1790, #1771 AC6: a CHANGES on the body alone, whose next verdict names the same head,
    changed no code and is no round."""

    def test_a_body_only_changes_followed_by_a_verdict_on_its_head_is_no_round(self):
        for after in ("APPROVE", "CHANGES"):
            with self.subTest(after=after):
                posts = [(at(1), COMMENT, body_only()), (at(2), COMMENT, body(after))]
                self.assertEqual(verdicts.changes_rounds(posts), 1 if after == "CHANGES" else 0)
        short = [(at(1), COMMENT, body_only(head=HEAD[:12])), (at(2), COMMENT, body("APPROVE"))]
        self.assertEqual(verdicts.changes_rounds(short), 0)

    def test_three_code_rounds_and_one_body_round_count_three(self):
        other = "f" * 40
        posts = [(at(1), COMMENT, body("CHANGES", other)), (at(2), COMMENT, body("CHANGES", other)),
                 (at(3), COMMENT, body("CHANGES", other)), (at(4), COMMENT, body_only()),
                 (at(5), COMMENT, body("APPROVE"))]
        self.assertEqual(verdicts.changes_rounds(posts), 3)

    def test_other_body_only_forms_count_as_today(self):
        other = "f" * 40
        for name, posts, rounds in (
            ("a verdict on another head next",
             [(at(1), COMMENT, body_only()), (at(2), COMMENT, body("APPROVE", other))], 1),
            ("no verdict next", [(at(1), COMMENT, body_only())], 1),
            ("a next verdict without a head",
             [(at(1), COMMENT, body_only()), (at(2), COMMENT, body("APPROVE", None))], 1),
            ("an unmarked CHANGES", [(at(1), COMMENT, body("CHANGES")),
                                     (at(2), COMMENT, body("APPROVE"))], 1),
            ("a marked APPROVE", [(at(1), COMMENT, body_only("APPROVE")),
                                  (at(2), COMMENT, body("APPROVE"))], 0),
            ("a marked CHANGES without a head",
             [(at(1), COMMENT, body_only(head="none")), (at(2), COMMENT, body("APPROVE"))], 1),
            ("another scope", [(at(1), COMMENT, body_only(scope="REVIEW-SCOPE: code")),
                               (at(2), COMMENT, body("APPROVE"))], 1),
            ("the mark in a code fence",
             [(at(1), COMMENT, body_only(scope="```\nREVIEW-SCOPE: body\n```")),
              (at(2), COMMENT, body("APPROVE"))], 1),
            ("the mark in an HTML comment",
             [(at(1), COMMENT, body_only(scope="<!--\nREVIEW-SCOPE: body\n-->")),
              (at(2), COMMENT, body("APPROVE"))], 1),
        ):
            with self.subTest(case=name):
                self.assertEqual(verdicts.changes_rounds(posts), rounds)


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


HEADER = "| Criterion | Result | Evidence |\n|---|---|---|\n"


def table(*rows):
    """The Reviewer's strict table (#1771): the header, its delimiter row, then `rows`."""
    return HEADER + "".join(f"{row}\n" for row in rows)


class StrictTableTest(unittest.TestCase):
    """#1771 AC1: the table `| Criterion | Result | Evidence |` answers each AC<n> and STORY."""

    def test_each_row_of_the_table_answers_its_id_or_the_story(self):
        text = "Findings: none.\n\n" + table("| AC1 | MET | test_advertise passes |",
                                             "| AC2 | PARTIAL | the README half |",
                                             "| STORY | MET | the gate passes on the head |")
        self.assertEqual(verdicts.table_answers(text),
                         {"AC1": ["MET"], "AC2": ["PARTIAL"], "STORY": ["MET"]})

    def test_an_escaped_pipe_in_the_evidence_does_not_split_the_row(self):
        text = table(r"| AC1 | MET | `grep -E 'a\|b'` prints both |", r"| STORY | MET | x \| y |")
        self.assertEqual(verdicts.table_answers(text), {"AC1": ["MET"], "STORY": ["MET"]})

    def test_an_evidence_cell_holding_only_html_comments_is_empty(self):
        # #1926 round 1: GitHub shows such a cell empty; text beside a comment is evidence.
        for cell, evidence in (("<!-- a test -->", ""), ("<!-- a --> <!-- b -->", ""),
                               ("<!-- a --> - ", ""), ("<!-- a --> a test", "<!-- a --> a test")):
            with self.subTest(cell=cell):
                self.assertEqual(verdicts.table_rows(table(f"| AC1 | MET | {cell} |")),
                                 [verdicts.Row("AC1", "MET", evidence)])

    def test_the_table_is_read_in_one_pass_of_the_strict_reader(self):
        # #1926 round 1: one `strict_lines` call per body, not one per line (quadratic), with
        # the rows it keeps unchanged.
        calls = []

        def counted(text):
            calls.append(text)
            return strict_lines(text)

        rows = [f"| AC{n} | MET | test {n} |" for n in range(1, 301)]
        text = f"```\n{table('| AC1 | MET | x |')}```\n" + table(*rows)
        with mock.patch.object(verdicts, "strict_lines", counted):
            found = verdicts.table_rows(text)
        self.assertEqual(len(calls), 1)
        self.assertEqual(found, [verdicts.Row(f"AC{n}", "MET", f"test {n}")
                                 for n in range(1, 301)])

    def test_a_met_row_the_strict_reader_skips_answers_nothing(self):
        rows = table("| AC1 | MET | a test |")
        for name, text in {
            "a code fence": f"```\n{rows}```\n",
            "a tilde fence indented two spaces": f"  ~~~\n{rows}  ~~~\n",
            "an unclosed fence": f"```\n{rows}",
            "an HTML comment": f"<!--\n{rows}-->\n",
            "an HTML block": f"<details>\n{rows}</details>\n",
            "a code block": "".join(f"    {line}\n" for line in rows.splitlines()),
            "a row inside a comment below a shown header": f"{HEADER}<!--\n| AC1 | MET | x |\n-->\n",
        }.items():
            with self.subTest(form=name):
                self.assertEqual(verdicts.table_answers(text), {})

    def test_a_short_row_the_strict_reader_skips_still_counts(self):
        rows = table("| AC1 | NOT MET | the test fails |")
        for text in (f"```\n{rows}", f"<!--\n{rows}-->\n", f"<details>\n{rows}</details>\n"):
            with self.subTest(text=text):
                self.assertEqual(verdicts.table_answers(text), {"AC1": ["NOT MET"]})

    def test_a_met_row_outside_a_strict_table_answers_nothing(self):
        # No header, another header, no delimiter row, a missing pipe, a fourth cell, or a
        # row after the table ended at a line that is no row.
        for text in ("| AC1 | MET | a test |\n",
                     "| Id | Status | Proof |\n|---|---|---|\n| AC1 | MET | a test |\n",
                     "| Criterion | Result | Evidence |\n| AC1 | MET | a test |\n",
                     table("| AC1 | MET | a test"),
                     table("| AC1 | MET | a test | more |"),
                     table("| AC2 | MET | x |") + "Text.\n| AC1 | MET | a test |\n",
                     table("| ac1 | MET | a test |", "| AC1 | met | a test |")):
            with self.subTest(text=text):
                self.assertNotIn("AC1", verdicts.table_answers(text))


class TableBesidePlainLinesTest(unittest.TestCase):
    """#1771 AC2: a short row and a plain `AC<n>: MET` line for one id give both answers."""

    def test_a_short_row_and_a_plain_met_line_give_both_answers(self):
        for short in ("PARTIAL", "NOT MET"):
            for text in (table(f"| AC1 | {short} | half done |") + "\nAC1: MET\n",
                         "AC1: MET - a test\n\n" + table(f"| AC1 | {short} | x |")):
                with self.subTest(text=text):
                    self.assertCountEqual(verdicts.table_answers(text)["AC1"], ["MET", short])

    def test_every_short_row_github_shows_gives_both_answers(self):
        # #1926 round 1: GitHub shows each of these rows as AC1 marked short of MET (GFM
        # tables): text after the result in its cell, a `\|` inside the result cell, no
        # leading or no trailing pipe or neither, spaces around the row, fewer cells.
        for short in ("PARTIAL", "NOT MET"):
            for row in (f"| AC1 | {short} (half done) | x |", f"| AC1 | {short} - half | x |",
                        rf"| AC1 | {short} \| half | x |", f"AC1 | {short} | x",
                        f"AC1 | {short} | x |", f"| AC1 | {short} | x", f"|AC1|{short}|x|",
                        f"  | AC1 | {short} | x |  ", f"| AC1 | {short} |"):
                text = table("| AC2 | MET | y |", row) + "\nAC1: MET\n"
                with self.subTest(row=row):
                    self.assertCountEqual(verdicts.table_answers(text)["AC1"], ["MET", short])

    def test_a_longer_word_or_an_escaped_id_pipe_is_no_short_row(self):
        # The result cell starts with another word, or the id and the result share one cell.
        for row in ("| AC1 | NOT METAL | x |", "| AC1 | PARTIALLY | x |",
                    r"| AC1 \| NOT MET | x |", r"AC1 \| PARTIAL | x"):
            text = table("| AC2 | MET | y |", row) + "\nAC1: MET\n"
            with self.subTest(row=row):
                self.assertEqual(verdicts.table_answers(text)["AC1"], ["MET"])

    def test_a_met_row_and_a_plain_short_line_give_both_answers(self):
        text = table("| AC1 | MET | a test |") + "\nAC1: PARTIAL\n"
        self.assertCountEqual(verdicts.table_answers(text)["AC1"], ["MET", "PARTIAL"])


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
