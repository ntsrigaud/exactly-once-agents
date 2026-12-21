"""Tests for scripts/lib/closing.py, the one reader of the tickets a PR closes (#1337).

PR Hygiene (`scripts/pr_checks.py`, the Acceptance Evidence and Ticket Ownership rows) and the
merge helper (`scripts/agent_merge.py`, gate `criteria`) read a PR body's closing references
and decide a PR's exemption through it, so a PR one check judges is never skipped by the other.
The rule is the lesson of #1164: read more, never less, and fail closed.

Run: python3 -m unittest discover -s .agents/policy/tests -p 'test_closing.py' -v
"""
import re
import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO_ROOT / "scripts"))

from lib import closing  # noqa: E402

REPO = "owner/name"


class ReadTest(unittest.TestCase):
    """AC1: one reader names the same closed tickets for every closing form."""

    def test_every_closing_form_of_this_repository_names_the_ticket(self):
        for body in ("Closes #7", "Closes: #7", "closes:#7", "CLOSES #7", "fixed #7",
                     "Resolves: #7", "Closes owner/name#7", "Fixes Owner/Name#7",
                     "Closes https://github.com/owner/name/issues/7",
                     "resolved: https://github.com/OWNER/name/issues/7#issuecomment-1",
                     "- **Issue Reference**: Closes #7 (the ticket)"):
            with self.subTest(body=body):
                self.assertEqual(closing.read(body, REPO), closing.Closed([7], []))

    def test_a_reference_that_does_not_close_names_nothing(self):
        for body in ("Refs #7", "Part of #7", "closes the gap in #7", "Closes #7a",
                     "enclosed #7", "Closes https://github.com/owner/name/pull/7", ""):
            with self.subTest(body=body):
                self.assertEqual(closing.read(body, REPO), closing.Closed([], []))

    def test_fenced_blocks_are_skipped(self):
        for body in ("Refs #1\n```\nCloses #7\n```", "Refs #1\n~~~\nCloses owner/name#7\n~~~"):
            with self.subTest(body=body):
                self.assertEqual(closing.read(body, REPO).tickets, [])

    def test_an_inline_code_span_is_read(self):
        # #1337 AC1, amended: no inline span is skipped, since each review of #1486 found span
        # input that hid a real reference: here backticks paired across a link destination and
        # an email autolink. An example belongs in a fenced block.
        for body in ("Refs #1, for example `Closes #7`", "Refs #1 ``Closes #7``",
                     "See [a](x`y) Closes #7 `", "x <1`@x.co> Closes #7 `"):
            with self.subTest(body=body):
                self.assertEqual(closing.read(body, REPO).tickets, [7])

    def test_a_backtick_that_does_not_close_on_its_line_stays_text(self):
        for body in ("a ` stray backtick, then Closes #7", "`start\nCloses #7 end`",
                     "text ``` mid-line, then Closes #7"):
            with self.subTest(body=body):
                self.assertEqual(closing.read(body, REPO).tickets, [7])

    def test_an_escaped_backtick_opens_no_span(self):
        # A backslash-escaped backtick is a literal character on GitHub: no span hides the
        # reference, so it is read (review of #1486, input a).
        for body in (r"Refs #1 \`Closes #7\`", r"Refs #1 \` Closes #7 `x`"):
            with self.subTest(body=body):
                self.assertEqual(closing.read(body, REPO).tickets, [7])

    def test_a_backtick_fence_with_a_backtick_in_its_info_string_is_no_fence(self):
        # CommonMark 4.5: the info string of a backtick fence holds no backtick, so the line is
        # text and the lines after it are read, closed by a later fence line or not (input b).
        for body in ("Refs #1\n```a`\nCloses #7", "Refs #1\n```a`\nCloses #7\n```"):
            with self.subTest(body=body):
                self.assertEqual(closing.read(body, REPO).tickets, [7])

    def test_a_fence_that_may_sit_in_a_list_item_is_read(self):
        # GitHub ends a list item, and a fence inside it, at a line with less indentation; the
        # reader cannot be sure where the item ends, so it reads such a fence (input c).
        for body in ("Refs #1\n- item\n  ```\nCloses #7",
                     "Refs #1\n- item\n  ```\n  x\nCloses #7\n```",
                     "Refs #1\n1. item\n   ~~~\nCloses #7\n   ~~~"):
            with self.subTest(body=body):
                self.assertEqual(closing.read(body, REPO).tickets, [7])

    def test_backticks_the_reader_cannot_pair_for_sure_stay_text(self):
        # A table cell, a span across lines, an HTML tag, or an HTML block can make GitHub pair
        # backticks otherwise than one line read alone: the reader skips no span there.
        for body in ("| `a | Closes #7 | b` |", "`a\nb` Closes #7 `c`",
                     'Refs #1 <a title="`">Closes #7 `x`', "<div>\n`Closes #7`\n</div>",
                     "<pre>\n\n`Closes #7`\n\n</pre>"):
            with self.subTest(body=body):
                self.assertEqual(closing.read(body, REPO).tickets, [7])

    def test_a_closed_fence_at_the_margin_is_skipped_whatever_it_holds(self):
        for body in ("Refs #1\n```\n  Closes #7\n```", "Refs #1\n ````md\n- a\n  Closes #7\n````",
                     "Refs #1\n~~~ a`b\nCloses #7\n~~~~", "- a\n\n```\nCloses #7\n```\n`x`"):
            with self.subTest(body=body):
                self.assertEqual(closing.read(body, REPO).tickets, [])

    def test_only_lf_cr_or_crlf_end_a_line(self):
        # CommonMark ends a line only at LF, CR or CRLF: a fence line after another break that
        # Python's splitlines knows is text on GitHub, so it hides nothing (review 2 of #1486).
        for sep in (" ", " ", "\x0c", "\x0b", "\x85", "\x1c", "\x1d", "\x1e"):
            with self.subTest(sep=repr(sep)):
                body = f"Refs #1\n\nx{sep}```\nCloses #7\ny{sep}```"
                self.assertEqual(closing.read(body, REPO).tickets, [7])
        for body in ("Refs #1\r\n```\r\nCloses #7\r\n```", "Refs #1\r```\rCloses #7\r```"):
            with self.subTest(body=body):
                self.assertEqual(closing.read(body, REPO).tickets, [])

    def test_only_spaces_and_tabs_make_a_blank_line(self):
        # A line of other white space continues the paragraph, so a backtick before it still
        # pairs with the one after it and the reference after that is text on GitHub.
        for space in ("\x0c", "\x0b", "\x85", "\xa0", " ", "　"):
            with self.subTest(space=repr(space)):
                body = f"Refs #1\n\na `b\n{space}\n`Closes #7`"
                self.assertEqual(closing.read(body, REPO).tickets, [7])

    def test_an_issue_number_is_ascii_digits(self):
        # GitHub's issue numbers are ASCII digits: a Unicode digit is no number, and a number
        # that runs into a character no ASCII word holds is still read.
        for body, tickets in (("Closes #٧", []), ("Closes #7٣", [7]),
                              ("Closes #7é", [7]), ("éCloses #7", [7]),
                              ("Closes owner/name#7٣", [7]),
                              ("Closes https://github.com/owner/name/issues/7٣", [7])):
            with self.subTest(body=body):
                self.assertEqual(closing.read(body, REPO).tickets, tickets)

    def test_each_ticket_is_named_once_in_number_order(self):
        body = "Closes #9\nFixes owner/name#7\nCloses https://github.com/owner/name/issues/9"
        self.assertEqual(closing.read(body, REPO).tickets, [7, 9])


class ForeignTest(unittest.TestCase):
    """AC2: a closing reference to another repository is reported, never read as nothing."""

    def test_another_repository_is_foreign(self):
        for body, named in (("Closes other/name#7", "other/name#7"),
                            ("Closes owner/other#7", "owner/other#7"),
                            ("Fixes https://github.com/other/name/issues/7", "other/name#7"),
                            ("Closes https://ghe.example.com/owner/name/issues/7",
                             "ghe.example.com/owner/name#7")):
            with self.subTest(body=body):
                found = closing.read(body, REPO)
                self.assertEqual(found.tickets, [])
                self.assertEqual(found.foreign, [named])
                self.assertTrue(found)

    def test_this_repository_and_another_are_both_named(self):
        found = closing.read("Closes #3\nCloses other/name#7", REPO)
        self.assertEqual(found, closing.Closed([3], ["other/name#7"]))

    def test_without_a_known_repository_a_qualified_reference_is_foreign(self):
        # Fail closed: an `owner/repo#n` that cannot be matched to this repository is reported.
        self.assertEqual(closing.read("Closes owner/name#7", None),
                         closing.Closed([], ["owner/name#7"]))
        self.assertEqual(closing.read("Closes #7", None), closing.Closed([7], []))

    def test_a_body_that_closes_nothing_is_falsy(self):
        self.assertFalse(closing.read("Refs #7", REPO))

    def test_the_repository_comes_from_a_github_url(self):
        for url in ("https://github.com/owner/name/pull/12", "https://github.com/owner/name.git",
                    "https://github.com/owner/name", "git@github.com:owner/name.git",
                    "ssh://git@github.com/owner/name.git", "https://github.com/owner/name/\n"):
            with self.subTest(url=url):
                self.assertEqual(closing.repository_of(url), REPO)
        for url in ("", None, 12, "/tmp/origin.git", "https://gitlab.com/owner/name.git",
                    "https://github.com/owner"):
            with self.subTest(url=url):
                self.assertIsNone(closing.repository_of(url))


class ReferencedTest(unittest.TestCase):
    """#1503: `referenced` reads the closing keywords and `Refs`, `References` and `Part of`
    with the one parser of the reference forms `read` uses."""

    def test_every_keyword_takes_every_form(self):
        for keyword in ("Closes", "fixed", "Resolves:", "Refs", "ref", "References", "Part of",
                        "part of:"):
            for target in ("#7", "GH-7", "owner/name#7", "https://github.com/owner/name/issues/7"):
                body = f"{keyword} {target}"
                with self.subTest(body=body):
                    self.assertEqual(closing.referenced(body, REPO), closing.Closed([7], []))

    def test_another_repository_is_foreign(self):
        self.assertEqual(closing.referenced("Refs other/name#7\nPart of #3", REPO),
                         closing.Closed([3], ["other/name#7"]))
        self.assertEqual(closing.referenced("Refs owner/name#7", None),
                         closing.Closed([], ["owner/name#7"]))

    def test_it_reads_what_read_reads_and_skips_what_read_skips(self):
        for body in ("Closes #7", "Fixes owner/name#7", "```\nRefs #7\n```", "prefers #7",
                     "Refs #7a", "Part of the plan #7", "See #7", ""):
            with self.subTest(body=body):
                closed, named = closing.read(body, REPO), closing.referenced(body, REPO)
                self.assertTrue(set(closed.tickets) <= set(named.tickets))
                self.assertEqual(named.tickets, [7] if closed.tickets else [])


class ExemptionTest(unittest.TestCase):
    """AC3: one exemption, decided from the head and the base together."""

    def test_sprint_changelog_and_release_prs_are_exempt(self):
        for base, head, kind in (
                ("dev", "feat/sprint-3-x", "sprint"),
                ("proto/demo", "feat/sprint-3-x", "sprint"),
                ("feat/sprint-3-x", "docs/sprint-3-changelog", "changelog"),
                ("main", "dev", "release"),
                ("dev", "chore/release-1.2.3", "release"),
                ("dev", "chore/release-v1.2.3", "release")):
            with self.subTest(base=base, head=head):
                self.assertEqual(closing.exempt_kind(base, head), kind)

    def test_a_head_name_alone_exempts_nothing(self):
        for base, head in (("feat/sprint-3-x", "feat/ticket-3.1-y"),
                           ("feat/sprint-4-x", "docs/sprint-3-changelog"),
                           ("feat/sprint-4-x", "feat/sprint-3-x"),
                           ("main", "feat/sprint-3-x"), ("main", "hotfix/1.2.4-fix"),
                           ("main", "chore/release-1.2.3"), ("dev", "fix/a-thing"),
                           ("proto/demo", "feat/ticket-3.1-y"), ("", ""),
                           ("dev", "chore/release-v١.٢.٣")):
            with self.subTest(base=base, head=head):
                self.assertIsNone(closing.exempt_kind(base, head))

    def test_a_non_ascii_digit_makes_no_sprint_or_changelog_pr(self):
        # The branch patterns read only ASCII digits (#1504): an Arabic-Indic or fullwidth three.
        for digit in ("٣", "３"):
            for base, head in ((f"feat/sprint-{digit}-x", f"docs/sprint-{digit}-changelog"),
                               ("feat/sprint-3-x", f"docs/sprint-{digit}-changelog"),
                               ("dev", f"feat/sprint-{digit}-x"),
                               ("proto/demo", f"feat/sprint-{digit}-x")):
                with self.subTest(base=base, head=head):
                    self.assertIsNone(closing.exempt_kind(base, head))


class SharedTest(unittest.TestCase):
    """AC1, AC3: both checks read through this module and keep no reader of their own."""

    def test_both_checks_import_the_shared_reader(self):
        for name in ("pr_checks.py", "agent_merge.py"):
            text = (REPO_ROOT / "scripts" / name).read_text(encoding="utf-8")
            with self.subTest(script=name):
                self.assertTrue(re.search(r"(?m)^from lib import .*\bclosing\b", text),
                                f"{name} does not import lib.closing")
                self.assertIsNone(re.search(r"(?m)^(?:CLOSING_REFERENCE|CLOSES|CODE_SPAN) = ",
                                            text), "a closed-ticket reader of its own")


if __name__ == "__main__":
    unittest.main()
