"""Tests for scripts/lib/acceptance.py, the one reader of a ticket's acceptance criterion ids.

Each item of a ticket's `## Acceptance Criteria` section starts with its id, `**AC<n>**`, and a
documentation-only criterion carries `(doc)` right after it (`agile-workflow` Section 1, #1163).
`scripts/sprint_preflight.py` reports the problems; later checks import `parse`.

Run: python3 -m unittest discover -s .agents/policy/tests -v
"""
import re
import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO_ROOT / "scripts"))

from lib import acceptance  # noqa: E402
from lib.acceptance import Criterion  # noqa: E402
import sprint_issues  # noqa: E402


def ticket(criteria, after="## Definition of Done\n- [ ] Tests pass.\n"):
    return ("**Ticket branch**: `feat/ticket-9.1-thing`\n\n## User Story\nAs a Lead,\n"
            "I want it,\nso that it works.\n\n## Acceptance Criteria\n" + criteria + "\n"
            + after)


class ParseTest(unittest.TestCase):
    def test_each_id_is_returned_with_its_text_in_order(self):
        body = ticket("- **AC1** Given x, When y, Then z.\n- **AC2** Given a, When b, Then c.\n")
        self.assertEqual(acceptance.parse(body), [
            Criterion("AC1", "test", "Given x, When y, Then z."),
            Criterion("AC2", "test", "Given a, When b, Then c."),
        ])

    def test_a_criterion_is_a_named_tuple_of_id_kind_and_text(self):
        criterion = acceptance.parse(ticket("- **AC7** Given x.\n"))[0]
        self.assertEqual((criterion.id, criterion.kind, criterion.text), ("AC7", "test", "Given x."))
        self.assertEqual(acceptance.TEST, "test")
        self.assertEqual(acceptance.DOC, "doc")

    def test_the_doc_marker_right_after_the_id_marks_a_documentation_criterion(self):
        body = ticket("- **AC1** Given x.\n- **AC2** (doc) Given Section 1, Then it says so.\n")
        self.assertEqual(acceptance.parse(body), [
            Criterion("AC1", "test", "Given x."),
            Criterion("AC2", "doc", "Given Section 1, Then it says so."),
        ])

    def test_a_doc_marker_elsewhere_does_not_make_a_documentation_criterion(self):
        for item in ("- **AC1** Given x (doc).\n", "- **AC1** Given (doc) x.\n",
                     "- **AC1** (Doc) Given x.\n", "- **AC1** (doc)Given x.\n"):
            with self.subTest(item=item):
                self.assertEqual(acceptance.parse(ticket(item))[0].kind, "test")

    def test_items_in_a_code_fence_are_ignored(self):
        for fence in ("```", "~~~", "````"):
            with self.subTest(fence=fence):
                body = ticket(f"- **AC1** Given x.\n{fence}markdown\n- **AC2** Given y.\n"
                              f"- Given an unnumbered one.\n{fence}\n- **AC3** Given z.\n")
                self.assertEqual([c.id for c in acceptance.parse(body)], ["AC1", "AC3"])
                self.assertEqual(acceptance.problems(body), [])

    def test_a_section_heading_inside_a_fence_does_not_start_the_section(self):
        body = ("```\n## Acceptance Criteria\n- **AC9** Given x.\n```\n"
                + ticket("- **AC1** Given y.\n"))
        self.assertEqual([c.id for c in acceptance.parse(body)], ["AC1"])

    def test_items_outside_the_section_are_not_criteria(self):
        body = ticket("- **AC1** Given x.\n",
                      after="## Definition of Done\n- [ ] **AC2** not a criterion.\n- [ ] Done.\n")
        self.assertEqual([c.id for c in acceptance.parse(body)], ["AC1"])
        self.assertEqual(acceptance.problems(body), [])

    def test_a_sub_heading_does_not_end_the_section(self):
        body = ticket("### Parser\n- **AC1** Given x.\n### Preflight\n- **AC2** Given y.\n")
        self.assertEqual([c.id for c in acceptance.parse(body)], ["AC1", "AC2"])

    def test_checkboxes_ordered_markers_and_crlf_are_read(self):
        body = ticket("- [ ] **AC1** Given x.\n* [x] **AC2** (doc) Given y.\n3. **AC3** Given z.\n"
                      "+ **AC4** Given w.\n").replace("\n", "\r\n")
        self.assertEqual(acceptance.parse(body), [
            Criterion("AC1", "test", "Given x."), Criterion("AC2", "doc", "Given y."),
            Criterion("AC3", "test", "Given z."), Criterion("AC4", "test", "Given w."),
        ])

    def test_nested_items_and_prose_are_not_criteria(self):
        body = ticket("Each criterion below has a test.\n\n- **AC1** Given x:\n  - a detail\n"
                      "    - a deeper detail\n- **AC2** Given y.\n")
        self.assertEqual([c.id for c in acceptance.parse(body)], ["AC1", "AC2"])
        self.assertEqual(acceptance.problems(body), [])

    def test_indented_continuation_lines_are_part_of_the_text(self):
        # #1327 AC3: a criterion wrapped over indented lines is returned whole.
        body = ticket("- **AC1** Given x,\n  When y,\n\tThen z.\n- **AC2** (doc) Given a,\n"
                      "   Then b.\n\n  A later paragraph.\n- **AC3**\n  Given c.\n")
        self.assertEqual(acceptance.parse(body), [
            Criterion("AC1", "test", "Given x, When y, Then z."),
            Criterion("AC2", "doc", "Given a, Then b."),
            Criterion("AC3", "test", "Given c."),
        ])
        self.assertEqual(acceptance.parse(body.replace("\n", "\r\n")), acceptance.parse(body))

    def test_a_nested_item_is_not_continuation_text(self):
        body = ticket("- **AC1** Given x:\n  - a detail\n  more detail\n- **AC2** Given y.\n")
        self.assertEqual([c.text for c in acceptance.parse(body)], ["Given x:", "Given y."])

    def test_an_item_without_an_id_is_not_returned(self):
        body = ticket("- **AC1** Given x.\n- Given y.\n")
        self.assertEqual([c.id for c in acceptance.parse(body)], ["AC1"])

    def test_a_duplicated_id_is_returned_each_time(self):
        body = ticket("- **AC1** Given x.\n- **AC1** Given y.\n")
        self.assertEqual([c.text for c in acceptance.parse(body)], ["Given x.", "Given y."])

    def test_a_body_without_the_section_has_no_criteria(self):
        for body in ("", None, "## Context\n- **AC1** Given x.\n"):
            with self.subTest(body=body):
                self.assertEqual(acceptance.parse(body), [])
                self.assertEqual(acceptance.problems(body), [])


class ProblemsTest(unittest.TestCase):
    def test_criteria_that_all_carry_ids_have_no_problem(self):
        body = ticket("- **AC1** Given x.\n- **AC2** (doc) Given y.\n- **AC10** Given z.\n")
        self.assertEqual(acceptance.problems(body), [])

    def test_an_item_without_an_id_is_named_with_the_fix(self):
        body = ticket("- **AC1** Given x.\n- [ ] Given y, When z, Then it works.\n")
        found = acceptance.problems(body)
        self.assertEqual(len(found), 1, found)
        self.assertIn("Given y, When z, Then it works.", found[0])
        self.assertIn("`**AC<n>**`", found[0])
        self.assertIn("`agile-workflow` Section 1", found[0])

    def test_a_malformed_id_counts_as_no_id(self):
        for item in ("- **AC0** Given x.\n", "- **AC01** Given x.\n", "- AC1 Given x.\n",
                     "- **ac1** Given x.\n", "- Given x. **AC1**\n", "- **AC** Given x.\n"):
            with self.subTest(item=item):
                found = acceptance.problems(ticket(item))
                self.assertEqual(len(found), 1, found)
                self.assertIn("`**AC<n>**`", found[0])

    def test_a_colon_after_the_id_is_named_as_such(self):
        # #1327 AC1: `**AC1**:` has an id; the message names the colon, not a missing id.
        for item in ("- **AC1**: Given x.\n", "- [ ] **AC12**:Given x.\n", "- **AC3**:\n"):
            with self.subTest(item=item):
                found = acceptance.problems(ticket(item))
                self.assertEqual(len(found), 1, found)
                self.assertIn("colon", found[0])
                self.assertIn(item.split("**")[1], found[0])
                self.assertNotIn("has no", found[0])
                self.assertNotIn("have no", found[0])
        self.assertEqual(acceptance.parse(ticket("- **AC1**: Given x.\n")), [])

    def test_a_long_criterion_is_shortened_in_its_problem(self):
        text = "Given " + "word " * 60
        found = acceptance.problems(ticket(f"- {text}\n"))
        self.assertEqual(len(found), 1, found)
        self.assertIn("Given word", found[0])
        self.assertLess(len(found[0]), len(text) + 50)

    def test_a_duplicated_id_is_named_once_with_the_fix(self):
        body = ticket("- **AC1** Given x.\n- **AC2** Given y.\n- **AC2** Given z.\n"
                      "- **AC2** (doc) Given w.\n")
        found = acceptance.problems(body)
        self.assertEqual(len(found), 1, found)
        self.assertIn("AC2", found[0])
        self.assertIn("3", found[0])
        self.assertIn("`**AC<n>**`", found[0])

    def test_each_problem_is_named(self):
        body = ticket("- Given x.\n- **AC1** Given y.\n- **AC1** Given z.\n- Given w.\n")
        found = acceptance.problems(body)
        self.assertEqual(len(found), 2, found)
        self.assertIn("Given x.", found[0])
        self.assertIn("Given w.", found[0])
        self.assertIn("AC1", found[1])

    def test_the_items_without_an_id_share_one_message_with_the_hint_once(self):
        # #1327 AC4: a ticket written before ids gets one message, not one per item.
        body = ticket("- Given a.\n- [ ] Given b.\n- Given c.\n")
        found = acceptance.problems(body)
        self.assertEqual(len(found), 1, found)
        for text in ("'Given a.'", "'Given b.'", "'Given c.'", "3"):
            self.assertIn(text, found[0])
        self.assertEqual(found[0].count(acceptance.HINT), 1, found[0])

    def test_a_second_section_heading_is_named(self):
        # #1327 AC2: the items under a second heading are not silently dropped.
        for second in ("## Acceptance Criteria\n- **AC2** Given y.\n",
                       "## Acceptance Criteria\n- Given y.\n"):
            with self.subTest(second=second):
                body = ticket("- **AC1** Given x.\n", after=second
                              + "## Definition of Done\n- [ ] Tests pass.\n")
                found = acceptance.problems(body)
                self.assertEqual(len(found), 1, found)
                self.assertIn("`## Acceptance Criteria`", found[0])
                self.assertIn("2", found[0])
                self.assertIn("heading", found[0])

    def test_a_second_section_heading_in_a_fence_is_not_named(self):
        body = ticket("- **AC1** Given x.\n",
                      after="```\n## Acceptance Criteria\n```\n## Definition of Done\n- [ ] Done.\n")
        self.assertEqual(acceptance.problems(body), [])

    def test_a_section_without_a_list_item_is_named(self):
        for criteria in ("", "Given x, When y, Then z.\n", "```\n- **AC1** Given x.\n```\n"):
            with self.subTest(criteria=criteria):
                found = acceptance.problems(ticket(criteria))
                self.assertEqual(len(found), 1, found)
                self.assertIn("no acceptance criterion", found[0])
                self.assertIn("`**AC<n>**`", found[0])


class FenceTest(unittest.TestCase):
    """Only code GitHub shows as code is skipped (#1505): the inputs the reviews of #1486 found
    hid a line GitHub shows as text are read."""

    def ids(self, criteria):
        return [c.id for c in acceptance.parse(ticket(criteria))]

    def test_a_backtick_fence_with_a_backtick_in_its_info_string_is_read(self):
        # CommonMark 4.5: the info string of a backtick fence holds no backtick.
        for close in ("", "```\n"):
            with self.subTest(close=close):
                body = f"- **AC1** Given x.\n```a`\n- **AC2** Given y.\n{close}"
                self.assertEqual(self.ids(body), ["AC1", "AC2"])

    def test_an_unclosed_fence_is_read(self):
        for fence in ("```", "~~~", "```md"):
            with self.subTest(fence=fence):
                self.assertEqual(self.ids(f"- **AC1** Given x.\n{fence}\n- **AC2** Given y.\n"),
                                 ["AC1", "AC2"])
        self.assertEqual(list(acceptance.unfenced_lines("a\n```\nb\n``` not a close\nc")),
                         ["a", "```", "b", "``` not a close", "c"])

    def test_a_fence_that_may_sit_in_a_list_item_is_read(self):
        # GitHub ends a list item, and a fence inside it, at a line with less indentation.
        for body in ("- **AC1** Given x:\n  ```\n- **AC2** Given y.\n  ```\n",
                     "- **AC1** Given x:\n   ~~~\n- **AC2** Given y.\n   ~~~\n"):
            with self.subTest(body=body):
                self.assertEqual(self.ids(body), ["AC1", "AC2"])

    def test_only_lf_cr_or_crlf_end_a_line(self):
        for sep in ("\u2028", "\u2029", "\x0c", "\x0b", "\x85", "\x1c", "\x1d", "\x1e"):
            with self.subTest(sep=repr(sep)):
                body = f"- **AC1** Given x.\nx{sep}```\n- **AC2** Given y.\ny{sep}```\n"
                self.assertEqual(self.ids(body), ["AC1", "AC2"])
        for end in ("\r\n", "\r"):
            with self.subTest(end=repr(end)):
                body = ticket("- **AC1** Given x.\n```\n- **AC2** Given y.\n```\n")
                self.assertEqual([c.id for c in acceptance.parse(body.replace("\n", end))],
                                 ["AC1"])

    def test_a_closed_fence_at_the_margin_is_still_skipped(self):
        for criteria in ("```\n- **AC2** Given y.\n```\n",
                         " ~~~ md\n- **AC2** Given y.\n~~~~\n",
                         "````\n```\n- **AC2** Given y.\n```\n````\n",
                         "~~~ a`b\n- **AC2** Given y.\n~~~\n"):
            with self.subTest(criteria=criteria):
                self.assertEqual(self.ids("- **AC1** Given x.\n" + criteria), ["AC1"])


class SharedFenceReaderTest(unittest.TestCase):
    """One fence reader, `scripts/lib/fences.py`, for every body reader (#1505 AC3)."""

    def test_the_readers_import_the_one_fence_reader(self):
        for name, package in (("lib/acceptance.py", r"\."), ("lib/closing.py", r"\."),
                              ("sprint_issues.py", r"lib\.")):
            source = (REPO_ROOT / "scripts" / name).read_text(encoding="utf-8")
            with self.subTest(script=name):
                found = re.search(rf"(?m)^from {package}fences import [^\n]*\bunfenced_lines\b",
                                  source)
                self.assertTrue(found, f"{name} does not import unfenced_lines from lib.fences")
                for copy in ("FENCE = ", "def unfenced_lines", "def _closer"):
                    self.assertNotIn(copy, source, f"{name} still holds `{copy}`")

    def test_the_names_stay_importable(self):
        self.assertIs(acceptance.unfenced_lines, sprint_issues.unfenced_lines)
        self.assertEqual(acceptance.unfenced_lines.__module__, "lib.fences")


if __name__ == "__main__":
    unittest.main()
