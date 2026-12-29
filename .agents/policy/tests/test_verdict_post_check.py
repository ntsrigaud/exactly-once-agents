"""A verdict's criterion table is judged when a reviewer posts it (#1850, #1771).

The command policy reads the `| Criterion | Result | Evidence |` table of a `REVIEW-VERDICT`
post as `scripts/lib/verdicts.py` reads it at the merge, and denies a post whose table has
another header, no `STORY` row, a result other than `MET`, `PARTIAL` or `NOT MET`, or an empty
evidence cell (AC1), an `APPROVE` that marks a row short of `MET` (AC2), or a plain `AC<n>:` or
`STORY:` answer line (AC3). Each such deny names its stated form, so the one corrected post is
recorded and is no deny redo. A verdict without a table and without a plain line is allowed as
before, and the policy's reading of a table row stays the reader's (AC4).

Run: python3 -m unittest discover -s .agents/policy/tests -p 'test_verdict_post_check.py' -v
"""
import json
import sys
import unittest
from pathlib import Path

POLICY_DIR = Path(__file__).resolve().parents[1]
REPO = POLICY_DIR.parents[1]
sys.path.insert(0, str(POLICY_DIR))
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(REPO / "scripts"))

import gate_on_stop  # noqa: E402
import policy  # noqa: E402
from lib import verdicts  # noqa: E402
# Every evaluation here judges the template's rules, never a project's own file (#1314).
from policy_isolation import setUpModule  # noqa: E402,F401
from test_example_verdicts import examples  # noqa: E402
from test_gate_on_stop_deny_redo import VerdictPostCase, denied, ran  # noqa: E402

PATH = "/tmp/r-42-k3Jq"
POST = f"gh pr comment 42 --body-file {PATH}"
HEAD = "0123456789abcdef0123456789abcdef01234567"
HEADER = ("| Criterion | Result | Evidence |", "|---|---|---|")
AC1, AC2, STORY = ("| AC1 | MET | the test passes; `tests on base: FAILED, exit 1` |",
                   "| AC2 | MET | README.md:42 on the head |",
                   "| STORY | MET | `python3 scripts/parse.py empty.txt` exits 2 |")
TABLE = (*HEADER, AC1, AC2, STORY)


def verdict(*lines, word="APPROVE"):
    """A verdict body holding `lines` between its findings and its verdict lines."""
    return "\n".join(("Findings: none.", "", *lines, "", f"REVIEW-VERDICT: {word}",
                      f"REVIEWED-HEAD: {HEAD}", ""))


def judge(body, agent="reviewer", command=POST):
    """The policy's decision on posting `body` from the body file of `command`."""
    return policy.evaluate(command, {}, agent=agent,
                           read_file=lambda path: body if path == PATH else None)


class VerdictTableCase(unittest.TestCase):
    def assert_denied(self, body, *words):
        decision = judge(body)
        self.assertEqual(decision.action, "deny", body)
        for text in words:
            self.assertIn(text, decision.reason)
        return decision.reason

    def assert_allowed(self, body):
        decision = judge(body)
        self.assertEqual(decision.action, "allow", (body, decision.reason))


class MalformedTableTest(VerdictTableCase):
    """AC1: a table with another header, no STORY row, another result, or an empty evidence
    cell is denied, and the reason shows the table and names the stated form."""

    MALFORMED = {
        "another header": verdict("| Id | Result | Evidence |", "|---|---|---|", AC1, AC2, STORY),
        "two header cells": verdict("| Criterion | Result |", "|---|---|", "| AC1 | MET |",
                                    "| STORY | MET |"),
        "no header": verdict(AC1, AC2, STORY),
        "no STORY row": verdict(*HEADER, AC1, AC2),
        "another result": verdict(*HEADER, "| AC1 | DONE | the test passes |", AC2, STORY),
        "a result with a note": verdict(*HEADER, "| AC1 | MET (mostly) | x |", AC2, STORY),
        "an empty evidence cell": verdict(*HEADER, AC1, "| AC2 | MET |  |", STORY),
        "a dash evidence cell": verdict(*HEADER, AC1, "| AC2 | MET | - |", STORY),
        "a comment evidence cell": verdict(*HEADER, AC1, "| AC2 | MET | <!-- x --> |", STORY),
        "four cells": verdict(*HEADER, AC1, "| AC2 | MET | a | b |", STORY),
        "a row without an id": verdict(*HEADER, AC1, "| AC 2 | MET | x |", STORY),
        "a fenced table": verdict("```", *TABLE, "```"),
        "a row indented as code": verdict(*HEADER, AC1, AC2, f"    {STORY}"),
    }

    def test_each_malformed_table_is_denied(self):
        for name, body in self.MALFORMED.items():
            with self.subTest(name=name):
                self.assert_denied(body)

    def test_the_reason_shows_the_table_and_names_the_stated_form(self):
        for name, body in self.MALFORMED.items():
            with self.subTest(name=name):
                reason = self.assert_denied(body, "| Criterion | Result | Evidence |",
                                            "|---|---|---|", "| STORY | MET |",
                                            "MET, PARTIAL or NOT MET",
                                            "Write the corrected verdict to the body file")
                self.assertTrue(reason.endswith(policy.STATED_FORM_NOTE), reason)
                self.assertTrue(policy.names_form(reason))

    def test_the_reason_names_what_is_wrong(self):
        for name, words in (("no STORY row", "no STORY row"),
                            ("another result", "`DONE`"),
                            ("an empty evidence cell", "empty Evidence cell"),
                            ("four cells", "4 cells"),
                            ("another header", "outside the criterion table")):
            with self.subTest(name=name):
                self.assert_denied(self.MALFORMED[name], words)

    def test_a_line_with_another_command_names_no_form(self):
        command = f"{POST} && gh pr view 42 --json comments"
        decision = judge(self.MALFORMED["no STORY row"], command=command)
        self.assertEqual(decision.action, "deny")
        self.assertFalse(policy.names_form(decision.reason), decision.reason)

    def test_only_a_reviewer_post_is_judged_so(self):
        decision = judge(self.MALFORMED["no STORY row"], agent="implementer")
        self.assertEqual(decision.action, "deny")
        self.assertNotIn("| Criterion | Result | Evidence |", decision.reason)


class CorrectedPostTest(VerdictPostCase):
    """AC1: after that deny, the one corrected post is recorded, is no deny redo, and the stop
    records it as the stated form."""

    POST = "gh pr comment 1634 --body-file verdict.md"
    VERDICT = verdict(*TABLE)
    MALFORMED = verdict(*HEADER, AC1, AC2)

    def reason(self):
        decision = policy.evaluate(self.POST, {}, agent="reviewer",
                                   read_file=lambda path: self.MALFORMED)
        self.assertEqual(decision.action, "deny")
        return decision.reason

    def test_the_corrected_post_is_recorded_and_is_no_redo(self):
        rewrite = "printf '%s\\n' 'Findings: none.' > verdict.md"
        groups = [denied("t1", self.POST, self.reason()), ran("t2", rewrite)]
        self.write_transcript(*groups)
        result = self.post()
        self.assertEqual(result.returncode, 0, result.stderr)
        [record] = self.verdicts()
        self.assertEqual((record["verdict"], record["head"]), ("APPROVE", HEAD))
        self.assertNotIn("void", record)
        self.write_transcript(*groups, ran("t3", self.POST), ran("t4", "rm verdict.md"))
        forms = []
        self.assertEqual(gate_on_stop.transcript_redos(str(self.transcript), str(self.root),
                                                       forms), [])
        self.assertEqual([form["run"] for form in forms], [self.POST])
        stop = self.stop(agent_type="reviewer")
        self.assertEqual(stop.returncode, 0, stop.stderr)
        self.assertEqual(self.records("deny_redo"), [])

    def test_a_second_malformed_post_is_a_second_deny(self):
        reason = self.reason()
        self.write_transcript(denied("t1", self.POST, reason), denied("t2", self.POST, reason),
                              ran("t3", self.POST))
        self.assertEqual([found["redo"] for found in gate_on_stop.transcript_redos(
            str(self.transcript), str(self.root))], [self.POST])


class ApproveWithShortRowTest(VerdictTableCase):
    """AC2: an APPROVE whose table marks an id or the story PARTIAL or NOT MET is denied,
    naming the row; a CHANGES with such a row is allowed."""

    def test_an_approve_with_a_short_row_is_denied_naming_it(self):
        for name, short in (("AC1", "NOT MET"), ("AC2", "PARTIAL"), ("STORY", "PARTIAL"),
                            ("STORY", "NOT MET")):
            rows = [row if not row.startswith(f"| {name} |") else
                    f"| {name} | {short} | half of it |" for row in TABLE]
            with self.subTest(name=name, short=short):
                reason = self.assert_denied(verdict(*rows), f"{name} {short}", "APPROVE")
                self.assertTrue(reason.endswith(policy.STATED_FORM_NOTE), reason)

    def test_a_changes_with_a_short_row_is_allowed(self):
        rows = (*HEADER, AC1, "| AC2 | PARTIAL | finding 1 |", "| STORY | NOT MET | finding 1 |")
        self.assert_allowed(verdict(*rows, word="CHANGES"))


class PlainAnswerLineTest(VerdictTableCase):
    """AC3: a plain `AC<n>: <result>` or `STORY: <result>` line, with or without the table,
    is denied, and the reason says to keep the table only."""

    LINES = ("AC1: MET", "STORY: MET", "AC2: PARTIAL", "- AC1: NOT MET - no test",
             "  * STORY: MET (it runs)", "    AC1: MET", "\tSTORY: NOT MET")

    def test_a_plain_line_is_denied_with_or_without_the_table(self):
        for line in self.LINES:
            for body in (verdict(line), verdict(*TABLE, "", line), verdict(line, "", *TABLE)):
                with self.subTest(line=line, body=body):
                    reason = self.assert_denied(body, "keep the table only")
                    self.assertTrue(reason.endswith(policy.STATED_FORM_NOTE), reason)

    def test_the_old_plain_verdict_is_denied(self):
        self.assert_denied(verdict("AC1: MET", "AC2: MET", "STORY: MET"), "keep the table only")


class NoTableTest(VerdictTableCase):
    """AC4: a verdict without a table and without a plain line is allowed and recorded as
    before; the examples a Reviewer is shown pass; the policy reads a row as the reader does."""

    def test_a_verdict_without_a_table_or_a_plain_line_is_allowed(self):
        for body in (verdict(), verdict(word="CHANGES"),
                     "1. defect, blocking: x\n\nREVIEW-VERDICT: CHANGES\nREVIEWED-HEAD: 0123456\n",
                     verdict("| Claim | Result | Evidence |", "|---|---|---|",
                             "| Changelog: a line | MET | the test |")):
            with self.subTest(body=body):
                self.assert_allowed(body)

    def test_a_post_without_a_verdict_line_is_not_judged(self):
        self.assert_allowed("AC1: MET\n\n| AC1 | DONE | |\n")
        self.assert_allowed("REVIEW-DRAFT: no verdict, review stopped by a policy deny\n\n"
                            "AC1: MET\n")

    def test_every_example_verdict_of_section_16_is_allowed(self):
        found = examples()
        self.assertTrue(found)
        for title, body, *_ in found:
            with self.subTest(example=title):
                self.assert_allowed(body)

    def test_a_well_formed_table_is_allowed(self):
        for rows in (TABLE,
                     ("| Criterion | Result | Evidence |", "|:---|:---:|---:|", AC1, AC2, STORY),
                     ("   | Criterion | Result | Evidence |", " |---|---|---|", f"  {AC1}",
                      STORY),
                     (*HEADER, r"| AC1 | MET | `a \| b` passes |", STORY)):
            with self.subTest(rows=rows):
                self.assert_allowed(verdict(*rows))


class RowReadingParityTest(unittest.TestCase):
    """AC4: the policy reads each row of the table as `table_rows` of scripts/lib/verdicts.py
    does, and on every body it allows, its rows answer exactly what `table_answers` reads."""

    def bodies(self):
        found = [body for _, body, *_ in examples()]
        found += list(MalformedTableTest.MALFORMED.values())
        found += [verdict(*TABLE), verdict(*TABLE, word="CHANGES"), verdict(),
                  verdict(*HEADER, AC1, "| AC2 | PARTIAL | x |", STORY, word="CHANGES"),
                  verdict(*HEADER, r"| AC1 | MET | a \| b |", "| STORY | NOT MET | x |"),
                  verdict("<!-- a note -->", *TABLE), verdict("<details>", *TABLE),
                  verdict("<details>", "", *TABLE), verdict("~~~", *TABLE, "~~~"),
                  verdict("- item", "  ```", *TABLE, "  ```"),
                  verdict(*HEADER, AC1, "not a row", AC2, STORY),
                  verdict(*HEADER, AC1, "", *HEADER, AC2, STORY),
                  verdict(*TABLE, "AC1: MET", "    STORY: PARTIAL"),
                  verdict("| Criterion | Result | Evidence |", "| --- | --- | --- |", AC1,
                          STORY),
                  verdict(*HEADER, "| AC1 | MET | x", STORY),
                  verdict(*(row.replace("\n", "\r\n") for row in TABLE)).replace("\n", "\r\n")]
        return found

    def test_the_policy_reads_each_row_as_the_reader_does(self):
        for body in self.bodies():
            with self.subTest(body=body):
                self.assertEqual(policy.verdict_table_rows(body),
                                 [tuple(row) for row in verdicts.table_rows(body)])

    def test_an_allowed_body_answers_what_table_answers_reads(self):
        allowed = 0
        for body in self.bodies():
            if judge(body).action != "allow":
                continue
            allowed += 1
            answers = {}
            rows = policy.verdict_table_rows(body)
            for name, result, _ in rows:
                if result == "MET":
                    answers.setdefault(name, []).append(result)
            for name, result, _ in rows:
                if result != "MET":
                    answers.setdefault(name, []).append(result)
            with self.subTest(body=body):
                self.assertEqual(answers, verdicts.table_answers(body))
        self.assertGreater(allowed, 5)

    def test_the_header_and_results_are_the_readers(self):
        self.assertEqual(json.dumps(policy._VERDICT_TABLE_HEADER),
                         json.dumps(verdicts.TABLE_HEADER))
        self.assertEqual(set(policy._VERDICT_RESULTS), {verdicts.MET, *verdicts.SHORT})


if __name__ == "__main__":
    unittest.main()
