"""Sets up or refactors the GitHub project board that Project Sync moves items on.

The target layout (template ADR 0006, the layout downstream projects converged on):

- a single-select Status field with the options in STATUS_OPTIONS, in that order;
- a "Pull request" text field, where Project Sync names each ticket's PR (#619);
- a "Sprints" table of sprint issues and a "Current sprint" board of their tickets (VIEWS);
- the built-in "Item closed" and "Auto-add sub-issues to project" workflows on (WORKFLOWS).

The command reads the board, plans the changes, and prints them. With --apply it makes them,
then reads the board back. With --check it exits 1 while anything differs. The API cannot set a
view's grouping, swimlanes, or sort, or turn on a built-in workflow, so those are printed as
steps to take in the GitHub UI, and --check counts them too.

Status options keep their IDs, so no item loses its status: options are reordered, renamed
(an option under another case, such as "In Progress", is reused), recoloured, and given their
descriptions, and options outside the target are kept at the end, never deleted. Views are
matched by name ignoring case and updated in place; other views are never touched. A second
run on a matching board plans nothing.

Usage, from the repository root:
    python3 .github/scripts/project_board.py [--apply | --check] [--project N] [--owner LOGIN]

The token is PROJECT_TOKEN, or else `gh auth token` (it needs the `project` scope:
`gh auth refresh -s project`). The board number is --project, or else
.agents/config.json → github_project_number; the owner is --owner, or else the repository
owner from `gh repo view`.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Callable, Union

CONFIG_PATH = ".agents/config.json"


class BoardError(Exception):
    """The board could not be read or changed."""


@dataclass(frozen=True)
class Option:
    id: str | None
    name: str
    color: str
    description: str


@dataclass(frozen=True)
class Field:
    id: str
    name: str
    data_type: str
    options: tuple[Option, ...] = ()


@dataclass(frozen=True)
class View:
    id: str
    number: int
    name: str
    layout: str
    filter: str
    visible: tuple[str, ...]  # field IDs
    group_by: tuple[str, ...]  # field names
    vertical_group_by: tuple[str, ...]  # field names
    sort_by: tuple[tuple[str, str], ...]  # (field name, ASC or DESC)


CARDINALITY_THRESHOLD = 200  # Recommended active board cardinality (N < 200)


@dataclass(frozen=True)
class Board:
    project_id: str
    fields: tuple[Field, ...]
    views: tuple[View, ...]
    workflows: dict[str, bool]
    item_count: int = 0


STATUS_OPTIONS = (
    Option(None, "Backlog", "GREEN", "This item hasn't been started"),
    Option(None, "Ready", "BLUE", "This is ready to be picked up"),
    Option(None, "In progress", "YELLOW", "This is actively being worked on"),
    Option(None, "In review", "PURPLE", "A pull request for this item is open for review"),
    Option(None, "Integrated", "PINK",
           "Merged into its integration branch; closes when the sprint reaches dev"),
    Option(None, "Done", "ORANGE", "Accepted into dev (closed)"),
)

# Visible fields by (name, data type). Built-in fields are found by data type, Status by name.
TITLE = ("Title", "TITLE")
STATUS = ("Status", "SINGLE_SELECT")
ASSIGNEES = ("Assignees", "ASSIGNEES")
LABELS = ("Labels", "LABELS")
LINKED_PRS = ("Linked pull requests", "LINKED_PULL_REQUESTS")
MILESTONE = ("Milestone", "MILESTONE")
PARENT = ("Parent issue", "PARENT_ISSUE")
PROGRESS = ("Sub-issues progress", "SUB_ISSUES_PROGRESS")
# A field the board does not have by default: created by name, and found by name and type.
PULL_REQUEST = ("Pull request", "TEXT")


@dataclass(frozen=True)
class UiStep:
    """A view setting the API cannot write: (View attribute, expected value, instruction)."""
    attribute: str
    expected: tuple
    instruction: str


@dataclass(frozen=True)
class TargetView:
    name: str
    layout: str
    filter: str
    fields: tuple[tuple[str, str], ...]
    ui_steps: tuple[UiStep, ...]


VIEWS = (
    TargetView(
        "Sprints", "TABLE_LAYOUT", "label:sprint is:issue",
        (TITLE, STATUS, LABELS, MILESTONE, PROGRESS),
        (UiStep("group_by", ("Milestone",), "set Group by to Milestone"),
         UiStep("sort_by", (("Title", "ASC"),), "set Sort by to Title ascending"))),
    TargetView(
        "Current sprint", "BOARD_LAYOUT", "is:issue -label:sprint -status:Done",
        (TITLE, ASSIGNEES, STATUS, LABELS, LINKED_PRS, PULL_REQUEST, MILESTONE, PARENT,
         PROGRESS),
        (UiStep("vertical_group_by", ("Status",), "set Column field to Status"),
         UiStep("group_by", ("Parent issue",), "set Swimlanes to Parent issue"))),
)

WORKFLOWS = (
    ("Item closed", 'turn on "Item closed" with "Set value" Status: Done'),
    ("Auto-add sub-issues to project", 'turn on "Auto-add sub-issues to project"'),
)


# --- Changes the API can make ---------------------------------------------------------------

@dataclass(frozen=True)
class SetStatusOptions:
    field_id: str
    options: tuple[Option, ...]
    details: tuple[str, ...]

    def describe(self) -> str:
        return "Status field: " + "; ".join(self.details)


@dataclass(frozen=True)
class CreateField:
    name: str
    data_type: str

    def describe(self) -> str:
        return f'Create field "{self.name}" ({self.data_type})'


@dataclass(frozen=True)
class CreateView:
    name: str
    layout: str
    filter: str
    field_ids: tuple[str, ...]
    field_names: tuple[str, ...] = ()

    def describe(self) -> str:
        return (f'Create view "{self.name}": {self.layout}, filter "{self.filter}", '
                f"fields {', '.join(self.field_names)}")


@dataclass(frozen=True)
class UpdateView:
    view_id: str
    current_name: str
    name: str | None = None
    layout: str | None = None
    filter: str | None = None
    field_ids: tuple[str, ...] | None = None
    details: tuple[str, ...] = ()

    def describe(self) -> str:
        return f'Update view "{self.current_name}": ' + "; ".join(self.details)


Change = Union[SetStatusOptions, CreateField, CreateView, UpdateView]


@dataclass
class Plan:
    changes: list[Change] = field(default_factory=list)
    manual_steps: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @property
    def differs(self) -> bool:
        return bool(self.changes or self.manual_steps)


# --- Planning (pure) ------------------------------------------------------------------------

def plan(board: Board) -> Plan:
    """The changes and UI steps that bring `board` to the target layout."""
    result = Plan()
    if board.item_count >= CARDINALITY_THRESHOLD:
        result.notes.append(
            f"The board has {board.item_count} items (recommended active cardinality N < "
            f"{CARDINALITY_THRESHOLD}). Archive closed cards older than 14-30 days to bound "
            "query pagination and reconciler runtime.")
    _plan_status(board, result)
    if _find_field(board, PULL_REQUEST) is None:
        result.changes.append(CreateField(*PULL_REQUEST))
    for target in VIEWS:
        _plan_view(board, target, result)
    for name, instruction in WORKFLOWS:
        enabled = next((on for wf, on in board.workflows.items() if wf.lower() == name.lower()),
                       False)
        if not enabled:
            result.manual_steps.append(f"Project settings, Workflows: {instruction}.")
    return result


def _status_field(board: Board) -> Field | None:
    return next((f for f in board.fields
                 if f.data_type == "SINGLE_SELECT" and f.name.lower() == "status"), None)


def _plan_status(board: Board, result: Plan) -> None:
    status = _status_field(board)
    if status is None:
        result.manual_steps.append(
            "Add a single-select field named Status to the project, then rerun this command.")
        return
    current = list(status.options)
    unused = list(current)
    desired, details = [], []
    for target in STATUS_OPTIONS:
        match = (next((o for o in unused if o.name == target.name), None)
                 or next((o for o in unused if o.name.lower() == target.name.lower()), None))
        if match is None:
            details.append(f"add '{target.name}' ({target.color})")
            desired.append(target)
            continue
        unused.remove(match)
        if match.name != target.name:
            details.append(f"rename '{match.name}' to '{target.name}'")
        if match.color != target.color:
            details.append(f"recolour '{target.name}' {match.color} -> {target.color}")
        if (match.description or "") != target.description:
            details.append(f"set the description of '{target.name}'")
        desired.append(Option(match.id, target.name, target.color, target.description))
    desired.extend(unused)
    kept = [o.id for o in desired if o.id is not None]
    if kept != [o.id for o in current]:
        details.append("order " + ", ".join(o.name for o in desired))
    if unused:
        details.append("keep the other options at the end: "
                       + ", ".join(o.name for o in unused))
    if desired != current:
        result.changes.append(SetStatusOptions(status.id, tuple(desired), tuple(details)))


def _find_field(board: Board, wanted: tuple[str, str]) -> Field | None:
    name, data_type = wanted
    if data_type == "SINGLE_SELECT":
        return _status_field(board) if name == "Status" else None
    if data_type == "TEXT":
        return next((f for f in board.fields
                     if f.data_type == data_type and f.name == name), None)
    return next((f for f in board.fields if f.data_type == data_type), None)


def _plan_view(board: Board, target: TargetView, result: Plan) -> None:
    fields = []
    for wanted in target.fields:
        found = _find_field(board, wanted)
        if found is None:
            result.notes.append(f'The board has no "{wanted[0]}" field; view "{target.name}" '
                                "is set up without it.")
        else:
            fields.append(found)
    field_ids = tuple(f.id for f in fields)
    field_names = tuple(f.name for f in fields)
    names = {f.id: f.name for f in board.fields}

    matches = sorted((v for v in board.views if v.name.lower() == target.name.lower()),
                     key=lambda v: v.number)
    if len(matches) > 1:
        result.notes.append(f'{len(matches)} views are named "{target.name}"; only view '
                            f"{matches[0].number} is managed.")
    view = matches[0] if matches else None
    if view is None:
        result.changes.append(CreateView(target.name, target.layout, target.filter, field_ids,
                                         field_names))
        result.manual_steps.extend(f'View "{target.name}": {step.instruction}.'
                                   for step in target.ui_steps)
        return

    update = {}
    details = []
    if view.name != target.name:
        update["name"] = target.name
        details.append(f'rename to "{target.name}"')
    if view.layout != target.layout:
        update["layout"] = target.layout
        details.append(f"layout {view.layout} -> {target.layout}")
    if view.filter.strip() != target.filter:
        update["filter"] = target.filter
        details.append(f'filter "{view.filter}" -> "{target.filter}"')
    if view.visible != field_ids:
        update["field_ids"] = field_ids
        shown = ", ".join(names.get(i, i) for i in view.visible) or "none"
        details.append(f"fields {shown} -> {', '.join(field_names)}")
    if update:
        result.changes.append(UpdateView(view.id, view.name, details=tuple(details), **update))
    for step in target.ui_steps:
        if _normalise(getattr(view, step.attribute)) != _normalise(step.expected):
            result.manual_steps.append(f'View "{target.name}": {step.instruction}.')


def _normalise(values: tuple) -> tuple:
    return tuple(v.lower() if isinstance(v, str) else (v[0].lower(), v[1]) for v in values)


# --- Execution ------------------------------------------------------------------------------

def option_payload(options) -> list[dict]:
    """The singleSelectOptions input: an `id` keeps an existing option and its item values."""
    payload = []
    for option in options:
        entry = {"id": option.id} if option.id is not None else {}
        entry.update(name=option.name, color=option.color, description=option.description)
        payload.append(entry)
    return payload


def execute(changes: list[Change], project_id: str, api) -> None:
    for change in changes:
        print(f"- {change.describe()}")
        if isinstance(change, SetStatusOptions):
            api.set_status_options(change.field_id, change.options)
        elif isinstance(change, CreateField):
            api.create_field(project_id, change.name, change.data_type)
        elif isinstance(change, CreateView):
            view_id = api.create_view(project_id, change.name, change.layout, change.field_ids)
            # createProjectV2View takes no filter; it is set by an update.
            api.update_view(view_id, filter=change.filter)
        else:
            api.update_view(change.view_id, name=change.name, layout=change.layout,
                            filter=change.filter, field_ids=change.field_ids)


def report(result: Plan, heading: str) -> None:
    if result.changes:
        print(heading)
        for change in result.changes:
            print(f"- {change.describe()}")
    if result.notes:
        print("Notes:")
        for note in result.notes:
            print(f"- {note}")
    if result.manual_steps:
        print("Steps to take in the GitHub UI (the API cannot make them), then rerun "
              "with --check:")
        for number, step in enumerate(result.manual_steps, 1):
            print(f"{number}. {step}")
    if not result.differs:
        print("The board matches the target layout.")


def run(mode: str, api, max_cards: int | None = None) -> int:
    """Runs one mode ("dry-run", "check", or "apply") against the board `api` reads."""
    board = api.read_board()
    result = plan(board)
    cardinality_exceeded = max_cards is not None and board.item_count > max_cards
    if cardinality_exceeded:
        result.notes.append(
            f"Card count {board.item_count} exceeds --max-cards limit of {max_cards}.")
    if mode == "apply" and result.changes:
        print("Applying:")
        execute(result.changes, board.project_id, api)
        created = any(isinstance(change, CreateField) for change in result.changes)
        board = api.read_board()
        result = plan(board)
        if cardinality_exceeded:
            result.notes.append(
                f"Card count {board.item_count} exceeds --max-cards limit of {max_cards}.")
        if created and result.changes:
            # A view shows a field only once it exists: a second pass adds the new field.
            execute(result.changes, board.project_id, api)
            result = plan(api.read_board())
            if cardinality_exceeded:
                result.notes.append(
                    f"Card count {board.item_count} exceeds --max-cards limit of {max_cards}.")
        report(result, "Changes still planned after applying (the board did not take them):")
        return 1 if (result.changes or cardinality_exceeded) else 0
    report(result, "Planned changes:")
    if mode == "check":
        return 1 if (result.differs or cardinality_exceeded) else 0
    if mode == "dry-run" and result.changes:
        print("Dry run: nothing was changed. Run with --apply to make these changes.")
    return 0


# --- GitHub ---------------------------------------------------------------------------------

_FIELD = "... on ProjectV2FieldCommon { id name }"
BOARD_QUERY = f"""
query($owner: String!, $number: Int!) {{
  repositoryOwner(login: $owner) {{
    ... on User {{ projectV2(number: $number) {{ ...Board }} }}
    ... on Organization {{ projectV2(number: $number) {{ ...Board }} }}
  }}
}}
fragment Board on ProjectV2 {{
  id
  items {{ totalCount }}
  fields(first: 100) {{ nodes {{
    ... on ProjectV2FieldCommon {{ id name dataType }}
    ... on ProjectV2SingleSelectField {{ options {{ id name color description }} }}
  }} }}
  views(first: 100) {{ nodes {{
    id number name layout filter
    fields(first: 100) {{ nodes {{ {_FIELD} }} }}
    groupByFields(first: 10) {{ nodes {{ {_FIELD} }} }}
    verticalGroupByFields(first: 10) {{ nodes {{ {_FIELD} }} }}
    sortByFields(first: 10) {{ nodes {{ direction field {{ {_FIELD} }} }} }}
  }} }}
  workflows(first: 100) {{ nodes {{ name enabled }} }}
}}
"""


def parse_board(project: dict) -> Board:
    """A Board from the projectV2 node BOARD_QUERY returns."""
    def nodes(connection):
        return [node for node in (connection or {}).get("nodes") or [] if node]

    fields = tuple(
        Field(node["id"], node["name"], node["dataType"], tuple(
            Option(o["id"], o["name"], o["color"], o.get("description") or "")
            for o in node.get("options") or []))
        for node in nodes(project.get("fields")) if "id" in node)
    views = tuple(
        View(id=node["id"], number=node["number"], name=node["name"], layout=node["layout"],
             filter=node.get("filter") or "",
             visible=tuple(f["id"] for f in nodes(node.get("fields")) if "id" in f),
             group_by=tuple(f["name"] for f in nodes(node.get("groupByFields")) if "name" in f),
             vertical_group_by=tuple(f["name"] for f in nodes(node.get("verticalGroupByFields"))
                                     if "name" in f),
             sort_by=tuple((s["field"]["name"], s["direction"])
                           for s in nodes(node.get("sortByFields"))
                           if (s.get("field") or {}).get("name")))
        for node in nodes(project.get("views")))
    workflows = {w["name"]: bool(w["enabled"]) for w in nodes(project.get("workflows"))}
    item_count = int(((project.get("items") or {}).get("totalCount")) or 0)
    return Board(project["id"], fields, views, workflows, item_count=item_count)


class GitHubBoard:
    """Reads and writes one project board through the GraphQL API."""

    def __init__(self, token: str, owner: str, number: int):
        self.token = token
        self.owner = owner
        self.number = number

    def _graphql(self, query: str, **variables):
        request = urllib.request.Request(
            "https://api.github.com/graphql", method="POST",
            data=json.dumps({"query": query, "variables": variables}).encode(),
            headers={"Authorization": f"Bearer {self.token}",
                     "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                result = json.loads(response.read())
        except urllib.error.HTTPError as error:
            detail = error.read().decode(errors="replace")
            raise BoardError(f"GraphQL request failed: HTTP {error.code}: {detail}") from error
        if result.get("errors"):
            raise BoardError(f"GraphQL error: {result['errors']}")
        return result["data"]

    def read_board(self) -> Board:
        data = self._graphql(BOARD_QUERY, owner=self.owner, number=self.number)
        project = (data.get("repositoryOwner") or {}).get("projectV2")
        if project is None:
            raise BoardError(
                f"{self.owner} has no project number {self.number}, or the token cannot read "
                "it (run `gh auth refresh -s project`).")
        return parse_board(project)

    def set_status_options(self, field_id: str, options) -> None:
        self._graphql(
            """mutation($input: UpdateProjectV2FieldInput!) {
              updateProjectV2Field(input: $input) { clientMutationId } }""",
            input={"fieldId": field_id, "singleSelectOptions": option_payload(options)})

    def create_view(self, project_id: str, name: str, layout: str, field_ids) -> str:
        data = self._graphql(
            """mutation($input: CreateProjectV2ViewInput!) {
              createProjectV2View(input: $input) { projectV2View { id } } }""",
            input={"projectId": project_id, "name": name, "layout": layout,
                   "configuration": {"visibleFieldIds": list(field_ids)}})
        return data["createProjectV2View"]["projectV2View"]["id"]

    def create_field(self, project_id: str, name: str, data_type: str) -> str:
        data = self._graphql(
            """mutation($input: CreateProjectV2FieldInput!) {
              createProjectV2Field(input: $input) {
                projectV2Field { ... on ProjectV2FieldCommon { id } } } }""",
            input={"projectId": project_id, "name": name, "dataType": data_type})
        return data["createProjectV2Field"]["projectV2Field"]["id"]

    def update_view(self, view_id: str, name=None, layout=None, filter=None,
                    field_ids=None) -> None:
        values = {"viewId": view_id}
        if name is not None:
            values["name"] = name
        if layout is not None:
            values["layout"] = layout
        if filter is not None:
            values["filter"] = filter
        if field_ids is not None:
            values["configuration"] = {"visibleFieldIds": list(field_ids)}
        self._graphql(
            """mutation($input: UpdateProjectV2ViewInput!) {
              updateProjectV2View(input: $input) { clientMutationId } }""",
            input=values)


# --- Settings and command line --------------------------------------------------------------

def _gh(args: list[str]) -> str:
    try:
        return subprocess.run(args, check=True, capture_output=True, text=True).stdout
    except FileNotFoundError as error:
        raise BoardError(f"{args[0]} is not installed.") from error
    except subprocess.CalledProcessError as error:
        raise BoardError(f"{' '.join(args)} failed: {error.stderr.strip()}") from error


def project_number(flag: int | None, config_path: str = CONFIG_PATH) -> int:
    """--project, or else github_project_number from the agent configuration."""
    if flag is not None:
        number = flag
    else:
        try:
            with open(config_path, encoding="utf-8") as handle:
                number = int(json.load(handle)["github_project_number"])
        except (OSError, KeyError, TypeError, ValueError) as error:
            raise BoardError(f"{config_path} has no valid github_project_number; pass "
                             "--project <number>.") from error
    if number < 1:
        raise BoardError(f"The project number must be positive, got {number}.")
    return number


def project_owner(flag: str | None, run: Callable[[list[str]], str] = _gh) -> str:
    """--owner, or else the owner of the current repository."""
    if flag:
        return flag
    return run(["gh", "repo", "view", "--json", "owner", "--jq", ".owner.login"]).strip()


def project_token(env=os.environ, run: Callable[[list[str]], str] = _gh) -> str:
    """PROJECT_TOKEN, or else the GitHub CLI's token."""
    token = env.get("PROJECT_TOKEN") or run(["gh", "auth", "token"]).strip()
    if not token:
        raise BoardError("No token: set PROJECT_TOKEN or run `gh auth login`.")
    return token


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Set up the project board's Status options, views, and workflows.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true", help="make the planned changes")
    mode.add_argument("--check", action="store_true",
                      help="exit 1 while the board differs from the target layout")
    parser.add_argument("--project", type=int, help="board number (default: "
                        "github_project_number in .agents/config.json)")
    parser.add_argument("--owner", help="board owner (default: the repository owner)")
    parser.add_argument("--max-cards", type=int, default=None,
                        help="maximum expected card count on the board (e.g. 200); exits 1 in "
                             "--check mode if exceeded")
    return parser.parse_args(argv)


def mode_of(args: argparse.Namespace) -> str:
    return "apply" if args.apply else "check" if args.check else "dry-run"


def main(argv: list[str] | None = None) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    try:
        api = GitHubBoard(project_token(), project_owner(args.owner),
                          project_number(args.project))
        return run(mode_of(args), api, max_cards=args.max_cards)
    except BoardError as error:
        print(f"Error: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
