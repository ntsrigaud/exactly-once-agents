"""Tests for the project board setup: planning, execution, board parsing, and the CLI."""
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import project_board as pb  # noqa: E402

# The fields a project has by default, plus Status (built-in single-select).
FIELDS = (
    pb.Field("F_TITLE", "Title", "TITLE"),
    pb.Field("F_ASSIGNEES", "Assignees", "ASSIGNEES"),
    pb.Field("F_LABELS", "Labels", "LABELS"),
    pb.Field("F_PRS", "Linked pull requests", "LINKED_PULL_REQUESTS"),
    pb.Field("F_MILESTONE", "Milestone", "MILESTONE"),
    pb.Field("F_REPO", "Repository", "REPOSITORY"),
    pb.Field("F_PARENT", "Parent issue", "PARENT_ISSUE"),
    pb.Field("F_PROGRESS", "Sub-issues progress", "SUB_ISSUES_PROGRESS"),
    pb.Field("F_PR", "Pull request", "TEXT"),  # the sync names each ticket's PR here (#619)
)
TARGET_OPTIONS = [(o.name, o.color, o.description) for o in pb.STATUS_OPTIONS]
SPRINTS_FIELDS = ("F_TITLE", "F_STATUS", "F_LABELS", "F_MILESTONE", "F_PROGRESS")
CURRENT_FIELDS = ("F_TITLE", "F_ASSIGNEES", "F_STATUS", "F_LABELS", "F_PRS", "F_PR",
                  "F_MILESTONE", "F_PARENT", "F_PROGRESS")
ENABLED = {"Item closed": True, "Auto-add sub-issues to project": True,
           "Pull request merged": True}


def status_field(options):
    return pb.Field("F_STATUS", "Status", "SINGLE_SELECT", tuple(
        pb.Option(f"O{i}" if option_id is None else option_id, name, color, description)
        for i, (option_id, name, color, description) in enumerate(options)))


def target_status():
    return status_field([(f"O_{name}", name, color, description)
                         for name, color, description in TARGET_OPTIONS])


def sprints_view(**overrides):
    values = dict(id="V_SPRINTS", number=7, name="Sprints", layout="TABLE_LAYOUT",
                  filter="label:sprint is:issue", visible=SPRINTS_FIELDS,
                  group_by=("Milestone",), vertical_group_by=(),
                  sort_by=(("Title", "ASC"),))
    values.update(overrides)
    return pb.View(**values)


def current_view(**overrides):
    values = dict(id="V_CURRENT", number=8, name="Current sprint", layout="BOARD_LAYOUT",
                  filter="is:issue -label:sprint -status:Done", visible=CURRENT_FIELDS,
                  group_by=("Parent issue",), vertical_group_by=("Status",), sort_by=())
    values.update(overrides)
    return pb.View(**values)


def board(status=None, views=None, workflows=None, fields=FIELDS):
    status = target_status() if status is None else status
    all_fields = fields + ((status,) if status is not False else ())
    return pb.Board(
        project_id="P_1",
        fields=all_fields,
        views=tuple(views if views is not None else (sprints_view(), current_view())),
        workflows=dict(ENABLED if workflows is None else workflows),
    )


def board_14():
    """The template repository's own board (user project #14) before setup."""
    status = status_field([
        ("S_BACKLOG", "Backlog", "GREEN", "This item hasn't been started"),
        ("S_READY", "Ready", "BLUE", "This is ready to be picked up"),
        ("S_PROGRESS", "In progress", "YELLOW", "This is actively being worked on"),
        ("S_REVIEW", "In review", "PURPLE", "This item is in review"),
        ("S_DONE", "Done", "ORANGE", "This has been completed"),
    ])
    views = (
        pb.View("V1", 1, "Current iteration", "BOARD_LAYOUT", "", ("F_TITLE", "F_STATUS"),
                (), ("Status",), ()),
        pb.View("V2", 2, "Next iteration", "TABLE_LAYOUT", "", ("F_TITLE",), (), (), ()),
        pb.View("V3", 3, "Prioritized backlog", "BOARD_LAYOUT", "", ("F_TITLE",), (),
                ("Status",), ()),
        pb.View("V4", 4, "Roadmap", "ROADMAP_LAYOUT", "", ("F_TITLE",), (), (), ()),
        pb.View("V5", 5, "In review", "TABLE_LAYOUT", "status:\"In review\"", ("F_TITLE",),
                (), (), ()),
        pb.View("V6", 6, "My items", "TABLE_LAYOUT", "assignee:@me", ("F_TITLE",), (), (), ()),
    )
    return board(status=status, views=views)


def of_type(changes, kind):
    return [change for change in changes if isinstance(change, kind)]


class StatusOptionsTest(unittest.TestCase):
    def test_matching_options_plan_nothing(self):
        self.assertEqual(pb.plan(board()).changes, [])

    def test_missing_option_is_inserted_in_order_keeping_existing_ids(self):
        result = pb.plan(board_14())
        [change] = of_type(result.changes, pb.SetStatusOptions)
        self.assertEqual([o.name for o in change.options],
                         ["Backlog", "Ready", "In progress", "In review", "Integrated", "Done"])
        self.assertEqual([o.id for o in change.options],
                         ["S_BACKLOG", "S_READY", "S_PROGRESS", "S_REVIEW", None, "S_DONE"])
        self.assertEqual([(o.name, o.color, o.description) for o in change.options],
                         TARGET_OPTIONS)

    def test_options_are_reordered_to_the_target_order(self):
        options = [(f"O_{n}", n, c, d) for n, c, d in reversed(TARGET_OPTIONS)]
        [change] = pb.plan(board(status=status_field(options))).changes
        self.assertEqual([o.name for o in change.options], [n for n, _, _ in TARGET_OPTIONS])
        self.assertEqual([o.id for o in change.options],
                         [f"O_{n}" for n, _, _ in TARGET_OPTIONS])

    def test_extra_options_are_kept_at_the_end(self):
        options = [("O_BLOCKED", "Blocked", "RED", "Waiting on something")] + [
            (f"O_{n}", n, c, d) for n, c, d in TARGET_OPTIONS]
        [change] = pb.plan(board(status=status_field(options))).changes
        self.assertEqual(change.options[-1],
                         pb.Option("O_BLOCKED", "Blocked", "RED", "Waiting on something"))
        self.assertEqual(len(change.options), 7)

    def test_an_option_under_another_case_is_renamed_keeping_its_id(self):
        options = [(f"O_{n}", "In Progress" if n == "In progress" else n, c, d)
                   for n, c, d in TARGET_OPTIONS]
        [change] = pb.plan(board(status=status_field(options))).changes
        renamed = change.options[2]
        self.assertEqual((renamed.id, renamed.name), ("O_In progress", "In progress"))
        self.assertIn("rename 'In Progress' to 'In progress'", change.describe())

    def test_an_exact_name_wins_over_a_case_variant(self):
        options = [("O_VARIANT", "IN PROGRESS", "GRAY", "")] + [
            (f"O_{n}", n, c, d) for n, c, d in TARGET_OPTIONS]
        [change] = pb.plan(board(status=status_field(options))).changes
        self.assertEqual(change.options[2].id, "O_In progress")
        self.assertEqual(change.options[-1].id, "O_VARIANT")

    def test_colour_and_description_are_corrected(self):
        options = [(f"O_{n}", n, "GRAY" if n == "Ready" else c,
                    None if n == "Done" else d) for n, c, d in TARGET_OPTIONS]
        [change] = pb.plan(board(status=status_field(options))).changes
        self.assertEqual(change.options[1].color, "BLUE")
        self.assertEqual(change.options[5].description, "Accepted into dev (closed)")

    def test_a_board_without_a_status_field_gets_a_manual_step(self):
        result = pb.plan(board(status=False))
        self.assertEqual(of_type(result.changes, pb.SetStatusOptions), [])
        self.assertTrue(any("single-select field named Status" in s
                            for s in result.manual_steps))


class ViewsTest(unittest.TestCase):
    def test_matching_views_plan_nothing(self):
        result = pb.plan(board())
        self.assertEqual(result.changes, [])
        self.assertEqual(result.manual_steps, [])
        self.assertFalse(result.differs)

    def test_board_14_creates_both_views_and_touches_no_other(self):
        result = pb.plan(board_14())
        created = of_type(result.changes, pb.CreateView)
        self.assertEqual([(c.name, c.layout, c.filter) for c in created], [
            ("Sprints", "TABLE_LAYOUT", "label:sprint is:issue"),
            ("Current sprint", "BOARD_LAYOUT", "is:issue -label:sprint -status:Done"),
        ])
        self.assertEqual(created[0].field_ids, SPRINTS_FIELDS)
        self.assertEqual(created[1].field_ids, CURRENT_FIELDS)
        self.assertEqual(of_type(result.changes, pb.UpdateView), [])

    def test_board_14_needs_the_ui_steps_for_its_new_views_only(self):
        steps = pb.plan(board_14()).manual_steps
        self.assertEqual(len(steps), 4, steps)
        joined = "\n".join(steps)
        for expected in ("Milestone", "Title ascending", "Column field", "Parent issue"):
            self.assertIn(expected, joined)
        self.assertNotIn("workflow", joined)

    def test_views_are_matched_by_name_ignoring_case(self):
        result = pb.plan(board(views=(sprints_view(name="sprints"), current_view())))
        [change] = result.changes
        self.assertIsInstance(change, pb.UpdateView)
        self.assertEqual((change.view_id, change.name), ("V_SPRINTS", "Sprints"))
        self.assertIsNone(change.layout)
        self.assertIsNone(change.filter)
        self.assertIsNone(change.field_ids)

    def test_an_existing_view_is_updated_with_only_what_differs(self):
        view = current_view(layout="TABLE_LAYOUT", filter="is:issue",
                            visible=("F_TITLE", "F_STATUS"))
        [change] = pb.plan(board(views=(sprints_view(), view))).changes
        self.assertEqual(change.view_id, "V_CURRENT")
        self.assertIsNone(change.name)
        self.assertEqual(change.layout, "BOARD_LAYOUT")
        self.assertEqual(change.filter, "is:issue -label:sprint -status:Done")
        self.assertEqual(change.field_ids, CURRENT_FIELDS)

    def test_visible_fields_the_board_lacks_are_left_out_with_a_note(self):
        fields = tuple(f for f in FIELDS if f.data_type != "SUB_ISSUES_PROGRESS")
        views = (sprints_view(visible=SPRINTS_FIELDS[:-1]),
                 current_view(visible=CURRENT_FIELDS[:-1]))
        result = pb.plan(board(views=views, fields=fields))
        self.assertEqual(result.changes, [])
        self.assertTrue(any("Sub-issues progress" in note for note in result.notes))
        self.assertFalse(result.differs)

    def test_ui_steps_are_listed_for_grouping_and_sort_that_differ(self):
        views = (sprints_view(group_by=(), sort_by=(("Title", "DESC"),)),
                 current_view(vertical_group_by=(), group_by=()))
        result = pb.plan(board(views=views))
        self.assertEqual(result.changes, [])
        self.assertEqual(len(result.manual_steps), 4)
        self.assertTrue(result.differs)

    def test_ui_step_names_match_ignoring_case(self):
        views = (sprints_view(group_by=("milestone",), sort_by=(("title", "ASC"),)),
                 current_view())
        self.assertEqual(pb.plan(board(views=views)).manual_steps, [])

    def test_current_iteration_does_not_match_current_sprint(self):
        views = (pb.View("V1", 1, "Current iteration", "BOARD_LAYOUT", "", ("F_TITLE",),
                         (), ("Status",), ()),)
        result = pb.plan(board(views=views))
        self.assertEqual([c.name for c in of_type(result.changes, pb.CreateView)],
                         ["Sprints", "Current sprint"])


class PullRequestFieldTest(unittest.TestCase):
    """The `Pull request` text field the sync writes each ticket's PR into (#619)."""

    WITHOUT = tuple(f for f in FIELDS if f.name != "Pull request")

    def test_a_board_without_the_field_gets_it_and_the_view_shows_it(self):
        result = pb.plan(board(fields=self.WITHOUT, views=(
            sprints_view(), current_view(visible=tuple(f for f in CURRENT_FIELDS
                                                       if f != "F_PR")))))
        self.assertEqual(of_type(result.changes, pb.CreateField),
                         [pb.CreateField("Pull request", "TEXT")])
        self.assertIn('Create field "Pull request"', result.changes[0].describe())

    def test_a_field_of_another_type_is_not_taken(self):
        fields = self.WITHOUT + (pb.Field("F_X", "Pull request", "NUMBER"),)
        result = pb.plan(board(fields=fields))
        self.assertEqual(of_type(result.changes, pb.CreateField),
                         [pb.CreateField("Pull request", "TEXT")])

    def test_the_field_is_matched_by_its_exact_name_as_the_sync_looks_it_up(self):
        fields = self.WITHOUT + (pb.Field("F_PR", "pull request", "TEXT"),)
        self.assertEqual(of_type(pb.plan(board(fields=fields)).changes, pb.CreateField),
                         [pb.CreateField("Pull request", "TEXT")])

    def test_execute_creates_the_field_first(self):
        api = FakeApi([board()])
        with redirect_stdout(io.StringIO()):
            pb.execute([pb.CreateField("Pull request", "TEXT")], "P_1", api)
        self.assertEqual(api.calls, [("create_field", "P_1", "Pull request", "TEXT")])

    def test_apply_shows_a_field_it_created_in_the_view_in_a_second_pass(self):
        before = board(fields=self.WITHOUT, views=(
            sprints_view(), current_view(visible=tuple(f for f in CURRENT_FIELDS
                                                       if f != "F_PR"))))
        api = FakeApi([before, board(views=(sprints_view(), current_view(
            visible=tuple(f for f in CURRENT_FIELDS if f != "F_PR")))), board()])
        with redirect_stdout(io.StringIO()):
            code = pb.run("apply", api)
        self.assertEqual(code, 0)
        self.assertEqual([c[0] for c in api.calls], ["create_field", "update_view"])
        self.assertEqual(api.calls[1][5], CURRENT_FIELDS)


class WorkflowsTest(unittest.TestCase):
    def test_disabled_or_missing_workflows_get_ui_steps(self):
        result = pb.plan(board(workflows={"Item closed": False}))
        self.assertEqual(result.changes, [])
        self.assertEqual(len(result.manual_steps), 2)
        self.assertIn("Item closed", result.manual_steps[0])
        self.assertIn("Done", result.manual_steps[0])
        self.assertIn("Auto-add sub-issues to project", result.manual_steps[1])

    def test_workflow_names_match_ignoring_case(self):
        workflows = {"item closed": True, "auto-add sub-issues to project": True}
        self.assertEqual(pb.plan(board(workflows=workflows)).manual_steps, [])


class FakeApi:
    def __init__(self, boards):
        self.boards = list(boards)
        self.calls = []

    def read_board(self):
        return self.boards.pop(0) if len(self.boards) > 1 else self.boards[0]

    def set_status_options(self, field_id, options):
        self.calls.append(("set_status_options", field_id, options))

    def create_view(self, project_id, name, layout, field_ids):
        self.calls.append(("create_view", project_id, name, layout, field_ids))
        return f"NEW_{name}"

    def update_view(self, view_id, name=None, layout=None, filter=None, field_ids=None):
        self.calls.append(("update_view", view_id, name, layout, filter, field_ids))

    def create_field(self, project_id, name, data_type):
        self.calls.append(("create_field", project_id, name, data_type))
        return "F_PR"


class ExecuteTest(unittest.TestCase):
    def setUp(self):
        quiet = redirect_stdout(io.StringIO())
        quiet.__enter__()
        self.addCleanup(quiet.__exit__, None, None, None)

    def test_a_new_view_is_created_then_given_its_filter(self):
        api = FakeApi([board()])
        pb.execute([pb.CreateView("Sprints", "TABLE_LAYOUT", "label:sprint is:issue",
                                  SPRINTS_FIELDS, ())], "P_1", api)
        self.assertEqual(api.calls, [
            ("create_view", "P_1", "Sprints", "TABLE_LAYOUT", SPRINTS_FIELDS),
            ("update_view", "NEW_Sprints", None, None, "label:sprint is:issue", None),
        ])

    def test_status_options_and_view_updates_are_sent(self):
        api = FakeApi([board()])
        options = (pb.Option(None, "Integrated", "PINK", "x"),)
        pb.execute([pb.SetStatusOptions("F_STATUS", options, ()),
                    pb.UpdateView("V", "Sprints", filter="label:sprint")],
                   "P_1", api)
        self.assertEqual(api.calls, [
            ("set_status_options", "F_STATUS", options),
            ("update_view", "V", None, None, "label:sprint", None),
        ])

    def test_option_payload_keeps_ids_and_omits_missing_ones(self):
        payload = pb.option_payload((pb.Option("A", "Ready", "BLUE", "d"),
                                     pb.Option(None, "Integrated", "PINK", "e")))
        self.assertEqual(payload, [
            {"id": "A", "name": "Ready", "color": "BLUE", "description": "d"},
            {"name": "Integrated", "color": "PINK", "description": "e"},
        ])


class RunTest(unittest.TestCase):
    def run_mode(self, mode, boards):
        api = FakeApi(boards)
        out = io.StringIO()
        with redirect_stdout(out):
            code = pb.run(mode, api)
        return code, out.getvalue(), api

    def test_dry_run_prints_the_plan_and_writes_nothing(self):
        code, out, api = self.run_mode("dry-run", [board_14()])
        self.assertEqual(code, 0)
        self.assertEqual(api.calls, [])
        self.assertIn("Integrated", out)
        self.assertIn("Create view \"Sprints\"", out)
        self.assertIn("--apply", out)

    def test_check_fails_while_anything_differs(self):
        self.assertEqual(self.run_mode("check", [board_14()])[0], 1)

    def test_check_fails_on_manual_steps_alone(self):
        code, out, _ = self.run_mode("check", [board(workflows={})])
        self.assertEqual(code, 1)
        self.assertIn("Item closed", out)

    def test_check_passes_on_a_matching_board(self):
        code, out, _ = self.run_mode("check", [board()])
        self.assertEqual(code, 0)
        self.assertIn("matches", out)

    def test_apply_writes_then_reports_the_remaining_ui_steps(self):
        after = board(views=(sprints_view(group_by=(), sort_by=()),
                             current_view(group_by=(), vertical_group_by=())))
        code, out, api = self.run_mode("apply", [board_14(), after])
        self.assertEqual(code, 0)
        self.assertEqual([c[0] for c in api.calls],
                         ["set_status_options", "create_view", "update_view",
                          "create_view", "update_view"])
        self.assertIn("Column field", out)

    def test_apply_fails_when_the_board_still_differs_afterwards(self):
        code, _, _ = self.run_mode("apply", [board_14(), board_14()])
        self.assertEqual(code, 1)

    def test_a_second_apply_on_a_matching_board_writes_nothing(self):
        code, _, api = self.run_mode("apply", [board()])
        self.assertEqual(code, 0)
        self.assertEqual(api.calls, [])


def project_json():
    """A projectV2 node as the board query returns it."""
    def common(field):
        return {"id": field.id, "name": field.name, "dataType": field.data_type}
    status = {"id": "F_STATUS", "name": "Status", "dataType": "SINGLE_SELECT", "options": [
        {"id": "S1", "name": "Backlog", "color": "GREEN", "description": None}]}
    return {
        "id": "P_1",
        "fields": {"nodes": [common(f) for f in FIELDS] + [status]},
        "views": {"nodes": [{
            "id": "V1", "number": 1, "name": "Sprints", "layout": "TABLE_LAYOUT",
            "filter": None,
            "fields": {"nodes": [{"id": "F_TITLE", "name": "Title"}, {}]},
            "groupByFields": {"nodes": [{"id": "F_MILESTONE", "name": "Milestone"}]},
            "verticalGroupByFields": {"nodes": []},
            "sortByFields": {"nodes": [{"direction": "ASC",
                                        "field": {"id": "F_TITLE", "name": "Title"}}]},
        }]},
        "workflows": {"nodes": [{"name": "Item closed", "enabled": True}]},
    }


class ParseBoardTest(unittest.TestCase):
    def test_a_board_query_result_is_parsed(self):
        parsed = pb.parse_board(project_json())
        self.assertEqual(parsed.project_id, "P_1")
        status = next(f for f in parsed.fields if f.name == "Status")
        self.assertEqual(status.options, (pb.Option("S1", "Backlog", "GREEN", ""),))
        [view] = parsed.views
        self.assertEqual(view.filter, "")
        self.assertEqual(view.visible, ("F_TITLE",))
        self.assertEqual(view.group_by, ("Milestone",))
        self.assertEqual(view.sort_by, (("Title", "ASC"),))
        self.assertEqual(parsed.workflows, {"Item closed": True})


class SettingsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.config = os.path.join(tmp.name, "config.json")

    def write_config(self, **values):
        with open(self.config, "w", encoding="utf-8") as handle:
            json.dump(values, handle)

    def test_the_project_number_comes_from_the_config(self):
        self.write_config(github_project_number=7)
        self.assertEqual(pb.project_number(None, self.config), 7)

    def test_the_project_flag_overrides_the_config(self):
        self.write_config(github_project_number=7)
        self.assertEqual(pb.project_number(14, self.config), 14)

    def test_the_project_flag_works_without_a_number_in_the_config(self):
        self.write_config(project_name="skills")
        self.assertEqual(pb.project_number(14, self.config), 14)

    def test_a_missing_number_is_an_error(self):
        self.write_config(project_name="skills")
        with self.assertRaises(pb.BoardError):
            pb.project_number(None, self.config)

    def test_the_owner_flag_overrides_the_repository_owner(self):
        def run(_args):
            raise AssertionError("gh must not be called when --owner is given")
        self.assertEqual(pb.project_owner("someone", run), "someone")

    def test_the_owner_defaults_to_the_repository_owner(self):
        calls = []

        def run(args):
            calls.append(args)
            return "ntsrigaud\n"
        self.assertEqual(pb.project_owner(None, run), "ntsrigaud")
        self.assertEqual(calls, [["gh", "repo", "view", "--json", "owner",
                                  "--jq", ".owner.login"]])

    def test_the_token_comes_from_the_environment_first(self):
        def run(_args):
            raise AssertionError("gh must not be called when PROJECT_TOKEN is set")
        self.assertEqual(pb.project_token({"PROJECT_TOKEN": "t1"}, run), "t1")

    def test_the_token_falls_back_to_gh(self):
        self.assertEqual(pb.project_token({}, lambda args: "t2\n"), "t2")


class ArgumentsTest(unittest.TestCase):
    def test_default_mode_is_a_dry_run(self):
        args = pb.parse_args([])
        self.assertEqual((pb.mode_of(args), args.project, args.owner), ("dry-run", None, None))

    def test_apply_check_project_and_owner(self):
        self.assertEqual(pb.mode_of(pb.parse_args(["--apply"])), "apply")
        args = pb.parse_args(["--check", "--project", "14", "--owner", "ntsrigaud"])
        self.assertEqual((pb.mode_of(args), args.project, args.owner),
                         ("check", 14, "ntsrigaud"))

    def test_apply_and_check_exclude_each_other(self):
        with redirect_stdout(io.StringIO()), self.assertRaises(SystemExit):
            with open(os.devnull, "w", encoding="utf-8") as devnull:
                stderr, sys.stderr = sys.stderr, devnull
                try:
                    pb.parse_args(["--apply", "--check"])
                finally:
                    sys.stderr = stderr

    def test_max_cards_argument(self):
        args = pb.parse_args(["--check", "--max-cards", "200"])
        self.assertEqual(args.max_cards, 200)


class CardinalityTest(unittest.TestCase):
    def test_parse_board_parses_total_item_count(self):
        data = project_json()
        data["items"] = {"totalCount": 42}
        parsed = pb.parse_board(data)
        self.assertEqual(parsed.item_count, 42)

    def test_plan_adds_note_when_cardinality_reaches_threshold(self):
        b = board()
        b_large = pb.Board(b.project_id, b.fields, b.views, b.workflows, item_count=200)
        result = pb.plan(b_large)
        self.assertTrue(any("recommended active cardinality N < 200" in note for note in result.notes))
        self.assertTrue(any("Archive closed cards older than 14-30 days" in note for note in result.notes))

    def test_plan_does_not_add_note_when_cardinality_under_threshold(self):
        b = board()
        b_small = pb.Board(b.project_id, b.fields, b.views, b.workflows, item_count=50)
        result = pb.plan(b_small)
        self.assertFalse(any("cardinality" in note for note in result.notes))

    def test_run_check_with_max_cards_fails_when_exceeded(self):
        b = board()
        b_large = pb.Board(b.project_id, b.fields, b.views, b.workflows, item_count=250)
        api = FakeApi([b_large])
        with redirect_stdout(io.StringIO()):
            code = pb.run("check", api, max_cards=200)
        self.assertEqual(code, 1)

    def test_run_check_with_max_cards_passes_when_within_limit(self):
        b = board()
        b_small = pb.Board(b.project_id, b.fields, b.views, b.workflows, item_count=150)
        api = FakeApi([b_small])
        with redirect_stdout(io.StringIO()):
            code = pb.run("check", api, max_cards=200)
        self.assertEqual(code, 0)


if __name__ == "__main__":
    unittest.main()
