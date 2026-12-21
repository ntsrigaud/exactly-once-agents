"""Tests for the hotfix lane in scripts/lib/branches.py (template ADR 0043, #442).

Run: python3 -m unittest discover -s .agents/policy/tests -v
"""
import re
import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO_ROOT / "scripts"))

from lib import branches  # noqa: E402


class HotfixBranchTest(unittest.TestCase):
    def test_the_pattern_takes_a_semantic_version_and_a_lower_case_slug(self):
        for name in ("hotfix/0.22.1-notes-link", "hotfix/1.0.10-x", "hotfix/10.20.30-a1-b2"):
            with self.subTest(name=name):
                self.assertTrue(branches.HOTFIX_BRANCH.match(name))
        for name in ("hotfix/0.22-notes", "hotfix/0.22.1", "hotfix/0.22.1-", "hotfix/v0.22.1-x",
                     "hotfix/0.22.1-Notes", "hotfix/01.2.3-x", "hotfix/0.22.1_notes",
                     "hotfix/0.22.1-notes/link", "fix/0.22.1-notes", "chore/hotfix-0.22.1-x",
                     "feat/ticket-1.2-hotfix", "hotfix/0.22.1-notes link"):
            with self.subTest(name=name):
                self.assertIsNone(branches.HOTFIX_BRANCH.match(name))

    def test_a_four_part_version_is_a_hotfix_branch_too(self):
        # A calendar-versioned project adds a micro segment (`v0.26.45.1`, #613).
        for name in ("hotfix/0.26.45.1-notes", "hotfix/1.2.3.10-a1-b2"):
            with self.subTest(name=name):
                self.assertTrue(branches.HOTFIX_BRANCH.match(name))
        for name in ("hotfix/0.26.45.01-x", "hotfix/0.26.45.1.2-x", "hotfix/0.26.45.-x"):
            with self.subTest(name=name):
                self.assertIsNone(branches.HOTFIX_BRANCH.match(name))
        self.assertEqual(branches.hotfix_version("hotfix/0.26.45.1-notes"), (0, 26, 45, 1))
        self.assertTrue(branches.BACK_MERGE_BRANCH.match("chore/hotfix-0.26.45.1-into-dev"))

    def test_the_version_of_a_hotfix_branch(self):
        self.assertEqual(branches.hotfix_version("hotfix/0.22.1-notes-link"), (0, 22, 1))
        self.assertEqual(branches.hotfix_version("hotfix/1.0.10-x"), (1, 0, 10))
        for name in ("feat/ticket-1.2-x", "chore/hotfix-0.22.1-into-dev", "", None):
            with self.subTest(name=name):
                self.assertIsNone(branches.hotfix_version(name))

    def test_the_back_merge_branch(self):
        self.assertTrue(branches.BACK_MERGE_BRANCH.match("chore/hotfix-0.22.1-into-dev"))
        for name in ("chore/hotfix-0.22-into-dev", "chore/hotfix-0.22.1-into-main",
                     "fix/hotfix-0.22.1-into-dev", "chore/hotfix-0.22.1-into-dev-x"):
            with self.subTest(name=name):
                self.assertIsNone(branches.BACK_MERGE_BRANCH.match(name))

    def test_neither_is_a_ticket_sprint_or_ruled_branch(self):
        for name in ("hotfix/0.22.1-notes-link", "chore/hotfix-0.22.1-into-dev"):
            with self.subTest(name=name):
                self.assertIsNone(branches.TICKET_BRANCH.match(name))
                self.assertIsNone(branches.sprint_prefix(name))
                self.assertIsNone(branches.branch_kind(name))
                self.assertIsNone(branches.expected_rules("delegated", True, name))
                self.assertIsNone(branches.ruleset_file("delegated", name))


class ReleaseVersionTest(unittest.TestCase):
    def test_the_latest_release_is_the_highest_version_tag(self):
        tags = ["v0.9.0", "v0.10.0", "v0.10.1-rc.1", "latest", "v0.2.0", "0.11.0", "v0.10"]
        self.assertEqual(branches.latest_release(tags), (0, 10, 0))
        self.assertIsNone(branches.latest_release([]))
        self.assertIsNone(branches.latest_release(["latest", "0.1.0"]))

    def test_a_four_part_tag_is_a_release(self):
        tags = ["v0.26.45", "v0.26.45.1", "v0.26.44.3", "v0.26.45.01"]
        self.assertEqual(branches.latest_release(tags), (0, 26, 45, 1))
        self.assertEqual(branches.latest_release(["v0.26.45.1", "v0.26.46"]), (0, 26, 46))

    def test_the_next_hotfix_versions(self):
        # The next patch, and the next micro segment of the calendar-versioned scheme.
        self.assertEqual(branches.next_hotfix_versions((0, 22, 0)), ((0, 22, 1), (0, 22, 0, 1)))
        self.assertEqual(branches.next_hotfix_versions((0, 26, 45, 1)),
                         ((0, 26, 46), (0, 26, 45, 2)))

    def test_the_next_patch(self):
        self.assertEqual(branches.next_patch((0, 22, 0)), (0, 22, 1))
        self.assertEqual(branches.next_patch((1, 9, 9)), (1, 9, 10))


class HotfixLaneTest(unittest.TestCase):
    """`hotfix_lane(head, base)`: which maintainer-merged PR of the lane a head and base form."""

    def test_each_pr_of_the_lane(self):
        cases = {
            ("hotfix/0.22.1-notes-link", "main"): "hotfix",
            # A hotfix PR into another base is still a hotfix PR, refused as one.
            ("hotfix/0.22.1-notes-link", "dev"): "hotfix",
            ("main", "dev"): "back-merge",
            ("chore/hotfix-0.22.1-into-dev", "dev"): "back-merge",
            ("dev", "feat/sprint-27-hotfix-lane-runners"): "catch-up",
            ("dev", "feat/sprint-2b-x"): "catch-up",
        }
        for (head, base), kind in cases.items():
            with self.subTest(head=head, base=base):
                self.assertEqual(branches.hotfix_lane(head, base), kind)

    def test_other_routes_are_not_in_the_lane(self):
        for head, base in (("dev", "main"), ("feat/ticket-1.2-x", "feat/sprint-1-x"),
                           ("feat/sprint-1-x", "dev"), ("main", "feat/sprint-1-x"),
                           ("dev", "proto/demo"), ("chore/hotfix-0.22.1-into-dev", "main"),
                           ("fix/x", "dev"), ("", "")):
            with self.subTest(head=head, base=base):
                self.assertIsNone(branches.hotfix_lane(head, base))


class HotfixRouteProblemTest(unittest.TestCase):
    """`hotfix_route_problem(head, base, tags)`: what PR Hygiene fails on a lane branch."""

    TAGS = ["v0.21.0", "v0.22.0"]

    def test_a_hotfix_into_main_on_the_next_patch_passes(self):
        self.assertIsNone(branches.hotfix_route_problem("hotfix/0.22.1-x", "main", self.TAGS))

    def test_a_hotfix_into_another_base_fails(self):
        for base in ("dev", "feat/sprint-27-x"):
            with self.subTest(base=base):
                problem = branches.hotfix_route_problem("hotfix/0.22.1-x", base, self.TAGS)
                self.assertIn("into main", problem)
                self.assertIn(base, problem)
                self.assertIn("template ADR 0043", problem)

    def test_a_hotfix_that_is_not_the_next_patch_fails(self):
        for name in ("hotfix/0.22.2-x", "hotfix/0.22.0-x", "hotfix/0.23.0-x", "hotfix/0.21.1-x"):
            with self.subTest(name=name):
                problem = branches.hotfix_route_problem(name, "main", self.TAGS)
                self.assertIn("v0.22.0", problem)
                self.assertIn("hotfix/0.22.1-<slug>", problem)

    def test_a_four_part_hotfix_on_the_next_micro_segment_passes(self):
        tags = ["v0.26.44", "v0.26.45"]
        self.assertIsNone(branches.hotfix_route_problem("hotfix/0.26.45.1-x", "main", tags))
        self.assertIsNone(branches.hotfix_route_problem(
            "hotfix/0.26.45.2-x", "main", tags + ["v0.26.45.1"]))

    def test_a_four_part_hotfix_that_is_not_the_next_micro_segment_fails(self):
        for name, tags in (("hotfix/0.26.45.2-x", ["v0.26.45"]),
                           ("hotfix/0.26.45.0-x", ["v0.26.45"]),
                           ("hotfix/0.26.44.1-x", ["v0.26.45"]),
                           ("hotfix/0.26.45.1-x", ["v0.26.45", "v0.26.45.1"])):
            with self.subTest(name=name, tags=tags):
                problem = branches.hotfix_route_problem(name, "main", tags)
                self.assertIn("template ADR 0043", problem)
                self.assertIn(f"v{tags[-1][1:]}", problem)

    def test_the_route_message_names_both_schemes(self):
        problem = branches.hotfix_route_problem("hotfix/0.22.5-x", "main", self.TAGS)
        self.assertIn("hotfix/0.22.1-<slug>", problem)
        self.assertIn("hotfix/0.22.0.1-<slug>", problem)

    def test_a_hotfix_without_a_release_tag_fails(self):
        problem = branches.hotfix_route_problem("hotfix/0.1.1-x", "main", [])
        self.assertIn("no release tag", problem)

    def test_a_back_merge_branch_goes_into_dev(self):
        self.assertIsNone(
            branches.hotfix_route_problem("chore/hotfix-0.22.1-into-dev", "dev", self.TAGS))
        problem = branches.hotfix_route_problem("chore/hotfix-0.22.1-into-dev", "main", self.TAGS)
        self.assertIn("into dev", problem)

    def test_other_branches_are_not_checked(self):
        for head, base in (("main", "dev"), ("dev", "feat/sprint-1-x"), ("dev", "main"),
                           ("feat/ticket-1.2-x", "feat/sprint-1-x"), ("fix/x", "main"),
                           ("", "")):
            with self.subTest(head=head, base=base):
                self.assertIsNone(branches.hotfix_route_problem(head, base, []))


class TicketKindTest(unittest.TestCase):
    """One definition of a ticket branch of a sprint or of a patch sprint (#617)."""

    def test_a_sprint_ticket_branch(self):
        # Split tickets take a letter (36.1b, #487), and so do inserted sprints (2b).
        for name in ("feat/ticket-6.3-rebase", "fix/ticket-39.1-rebase-patch-sprint-branches",
                     "feat/ticket-36.1b-x", "ci/ticket-2b.3c-x", "docs/ticket-1.10-y.z_w"):
            with self.subTest(name=name):
                self.assertEqual(branches.ticket_kind(name), "sprint")

    def test_a_patch_sprint_ticket_branch_by_its_name(self):
        for name in ("fix/release-milestones-from-file", "feat/x", "chore/bump-2", "ci/a1-b2"):
            with self.subTest(name=name):
                self.assertEqual(branches.ticket_kind(name), "patch")

    def test_no_other_branch_is_a_ticket_branch(self):
        for name in ("main", "dev", "feat/sprint-39-release-lanes-and-ci", "feat/sprint-2b-x",
                     "proto/demo", "docs/sprint-38-changelog", "hotfix/0.22.1-notes-link",
                     "hotfix/0.26.45.1-notes", "chore/hotfix-0.22.1-into-dev",
                     "chore/hotfix-0.26.45.1-into-dev", "worktree-agent-a1b2", "experiment",
                     "chore/release-3.7.0", "chore/release-v3.7.0", "feat/ticket-1-no-number",
                     "feat/ticket-36.1bc-x", "feat/ticket-1.1-", "feat/ticket-1.1-a/b",
                     "fix/Upper", "Fix/x", "fix/x_y", "fix/x/y", "fix/-x", "fix/x-",
                     "wip/x", "feat/sprint-3", "fix/ticket-3", "", None):
            with self.subTest(name=name):
                self.assertIsNone(branches.ticket_kind(name))

    def test_the_shapes_name_both_kinds(self):
        self.assertIn("<type>/ticket-<N>.<M>-<slug>", branches.TICKET_SHAPES)
        self.assertIn("<type>/<slug>", branches.TICKET_SHAPES)
        self.assertIn("patch sprint", branches.TICKET_SHAPES)
        self.assertIn("**Ticket branch**:", branches.TICKET_SHAPES)

    def test_the_ticket_id_of_a_sprint_ticket_branch(self):
        self.assertEqual(branches.TICKET_ID.match("ci/ticket-2b.3c-x").groups(), ("2b.3", "c"))
        self.assertEqual(branches.TICKET_ID.match("fix/ticket-33.5-x").groups(), ("33.5", ""))
        self.assertIsNone(branches.TICKET_ID.match("fix/release-x"))


class AsciiDigitTest(unittest.TestCase):
    """Each pattern reads only the ASCII digits the template writes (#1504).

    Python's `\\d` matches every Unicode decimal digit, so a look-alike name such as
    `docs/sprint-<Arabic-Indic 3>-changelog` was read as a changelog branch.
    """

    # An Arabic-Indic three (U+0663) and a fullwidth three (U+FF13).
    DIGITS = ("٣", "３")

    def names(self, template):
        return [template.format(d=digit) for digit in self.DIGITS]

    def test_no_pattern_matches_a_non_ascii_digit(self):
        cases = (
            (branches.SPRINT_BRANCH.match, "feat/sprint-{d}-x", "feat/sprint-3-x"),
            (branches.TICKET_BRANCH.match, "fix/ticket-{d}.1-x", "fix/ticket-3.1-x"),
            (branches.TICKET_BRANCH.match, "fix/ticket-3.{d}-x", "fix/ticket-3.1-x"),
            (branches.CHANGELOG_BRANCH.match, "docs/sprint-{d}-changelog",
             "docs/sprint-3-changelog"),
            (branches.SPRINT_ID.match, "feat/sprint-{d}-x", "feat/sprint-3-x"),
            (branches.TICKET_SPRINT_ID.match, "fix/ticket-{d}.1-x", "fix/ticket-3.1-x"),
            (branches.TICKET_SPRINT_ID.match, "fix/ticket-3.{d}-x", "fix/ticket-3.1-x"),
            (branches.TICKET_ID.match, "fix/ticket-{d}.1-x", "fix/ticket-3.1-x"),
            (branches.TICKET_ID.match, "fix/ticket-3.{d}-x", "fix/ticket-3.1-x"),
            (branches._SPRINT_TICKET_NAME.fullmatch, "fix/ticket-{d}.1-x", "fix/ticket-3.1-x"),
            (branches._SPRINT_TICKET_NAME.fullmatch, "fix/ticket-3.{d}-x", "fix/ticket-3.1-x"),
            (branches._PATCH_TICKET_NAME.fullmatch, "fix/a{d}-b", "fix/a3-b"),
            (branches.HOTFIX_BRANCH.match, "hotfix/0.22.{d}-x", "hotfix/0.22.3-x"),
            (branches.HOTFIX_BRANCH.match, "hotfix/{d}.22.1-x", "hotfix/3.22.1-x"),
            (branches.HOTFIX_BRANCH.match, "hotfix/0.26.45.{d}-x", "hotfix/0.26.45.3-x"),
            (branches.BACK_MERGE_BRANCH.match, "chore/hotfix-0.22.{d}-into-dev",
             "chore/hotfix-0.22.3-into-dev"),
            (branches.RELEASE_TAG.match, "v0.22.{d}", "v0.22.3"),
            (branches.RELEASE_TAG.match, "v1{d}.0.0", "v13.0.0"),
        )
        for read, template, ascii_name in cases:
            self.assertTrue(read(ascii_name), ascii_name)
            for name in self.names(template):
                with self.subTest(name=name):
                    self.assertIsNone(read(name))

    def test_every_digit_pattern_is_ascii_only(self):
        # A pattern added later with `\d` and without re.ASCII fails here (#1504).
        found = {name: value for name, value in vars(branches).items()
                 if isinstance(value, re.Pattern) and "\\d" in value.pattern}
        self.assertIn("RELEASE_TAG", found)
        for name, pattern in sorted(found.items()):
            with self.subTest(pattern=name):
                self.assertTrue(pattern.flags & re.ASCII, f"{name} reads Unicode digits")

    def test_the_readers_take_no_look_alike_name(self):
        for name in self.names("fix/ticket-{d}.1-x"):
            with self.subTest(name=name):
                self.assertIsNone(branches.ticket_kind(name))
                self.assertIsNone(branches.sprint_prefix(name))
        for name in self.names("feat/sprint-{d}-x"):
            with self.subTest(name=name):
                self.assertIsNone(branches.branch_kind(name))
                self.assertIsNone(branches.hotfix_lane("dev", name))
        for name in self.names("hotfix/0.22.{d}-x"):
            with self.subTest(name=name):
                self.assertIsNone(branches.hotfix_version(name))
        self.assertIsNone(branches.latest_release(self.names("v0.22.{d}")))


class TicketLineBranchTest(unittest.TestCase):
    def test_only_the_first_line_of_a_body_names_the_ticket_branch(self):
        name = "fix/ticket-1.2-x"
        self.assertEqual(branches.ticket_line_branch(f"**Ticket branch**: `{name}`\n\n## Problem"),
                         name)
        for body in (f"## Problem\n**Ticket branch**: `{name}`", f"**Ticket branch**: {name}",
                     f"**Ticket branch**: `{name}` extra", "", None):
            with self.subTest(body=body):
                self.assertIsNone(branches.ticket_line_branch(body))


if __name__ == "__main__":
    unittest.main()
