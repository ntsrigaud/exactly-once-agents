"""Tests for scripts/sprint_preflight.py, which refuses a sprint dispatch the preflight forbids.

Before the Lead cuts a sprint branch or dispatches a ticket (`agile-workflow` Section 3,
`agent-delivery` Section 7), the script reads the sprint issue and its open ticket sub-issues
and fails while the sprint is still `proposed` in `delegated` mode, a ticket lacks a required
section or its branch line, the `## Tickets` table is over capacity, or
`scripts/agents_clean.py --check` finds leftovers of agent work in the current repository. A
fake `gh` on PATH serves the issues from a state file. Each test runs a copy of the scripts next
to its own `.agents/config.json`, from a checkout of its own, so neither the repository's
configuration nor its worktrees leak in.

Run: python3 -m unittest discover -s .agents/policy/tests -v
"""
import contextlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

from python_fake import write_python_fake
from script_harness import QUIET_GIT, bare_push_target, run_script as run_in_process

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = ("sprint_preflight.py", "sprint_issues.py", "sprint_sync.py", "agents_clean.py",
           "agent_merge.py", "owns_trace.py")
GIT_ENV = {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
           "GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "test@example.com",
           "GIT_COMMITTER_NAME": "Test", "GIT_COMMITTER_EMAIL": "test@example.com", **QUIET_GIT}
REPO = "acme/app"

FAKE_GH = textwrap.dedent('''\
    import json, os, sys
    args = sys.argv[1:]
    state = json.load(open(os.environ["FAKE_GH_STATE"]))
    with open(os.environ["FAKE_GH_LOG"], "a") as f:
        f.write(json.dumps(args) + "\\n")
    if args[:2] == ["repo", "view"]:
        print(state["repo"])
        sys.exit(0)
    if args[:2] == ["pr", "list"]:  # agents_clean.py's judgement of a head on origin
        branch = args[args.index("--head") + 1]
        if branch in state.get("fail_pulls", []):
            sys.stderr.write("HTTP 502: Bad Gateway\\n")
            sys.exit(1)
        print(json.dumps(state.get("pulls", {}).get(branch, [])))
        sys.exit(0)
    if args[0] != "api" or any(a in args for a in ("-X", "--method", "-f", "-F")):
        sys.exit("fake gh: unexpected call " + " ".join(args))
    endpoint = next(a for a in args[1:] if a.startswith("repos/"))
    parts = endpoint.split("/")
    if "/".join(parts[1:3]) != state["repo"]:
        sys.exit("fake gh: wrong repository " + endpoint)
    if "?" in parts[3]:  # the open issues of a milestone
        from urllib.parse import parse_qs, urlsplit
        split = urlsplit(endpoint)
        query = parse_qs(split.query)
        if query.get("labels") == ["sprint"] and query.get("state") == ["all"]:
            if "sprints" in state.get("fail", []):
                sys.stderr.write("HTTP 502: Bad Gateway\\n")
                sys.exit(1)
            print(json.dumps([i for i in state["issues"].values()
                              if {"name": "sprint"} in i.get("labels", [])]))
            sys.exit(0)
        if (split.path != "repos/" + state["repo"] + "/issues" or query.get("state") != ["open"]
                or len(query.get("milestone", [])) != 1):
            sys.exit("fake gh: unexpected issue list " + endpoint)
        if "--paginate" not in args or "--slurp" not in args:
            sys.exit("fake gh: issue list without --paginate --slurp")
        if "list" in state.get("fail", []):
            sys.stderr.write("HTTP 502: Bad Gateway\\n")
            sys.exit(1)
        items = [i for i in state["issues"].values() if i.get("state") == "open"
                 and str((i.get("milestone") or {}).get("number")) == query["milestone"][0]]
        print(json.dumps([items[i:i + 30] for i in range(0, len(items), 30)] or [[]]))
        sys.exit(0)
    number = parts[4]
    if number in state.get("fail", []):
        sys.stderr.write("HTTP 502: Bad Gateway\\n")
        sys.exit(1)
    if number not in state["issues"]:
        sys.stderr.write("HTTP 404: Not Found\\n")
        sys.exit(1)
    if endpoint.endswith("/sub_issues"):
        items = [state["issues"][n] for n in state["links"].get(number, [])]
        if "--paginate" not in args or "--slurp" not in args:
            sys.exit("fake gh: sub-issues without --paginate --slurp")
        print(json.dumps([items[i:i + 30] for i in range(0, len(items), 30)] or [[]]))
        sys.exit(0)
    print(json.dumps(state["issues"][number]))
''')

@contextlib.contextmanager
def own_helpers(directory):
    """Hide the modules named like the scripts in `directory` while one of them runs (#1618).

    A `sprint_issues` (or `lib`) that another test of the process imported from the project's
    own `scripts/` would serve the copy's imports: its CONFIG is the project's
    `.agents/config.json`, so an installed project's `github_repo` would replace the test's. The
    entries are hidden for the run; afterwards what the run imported under those names is
    dropped and the hidden ones return.
    """
    directory = Path(directory)
    names = {path.stem for path in directory.glob("*.py")}
    names |= {path.name for path in directory.iterdir() if (path / "__init__.py").is_file()}

    def shadowed():
        return [name for name in sys.modules if name.partition(".")[0] in names]

    saved = {name: sys.modules.pop(name) for name in shadowed()}
    try:
        yield
    finally:
        for name in shadowed():
            del sys.modules[name]
        sys.modules.update(saved)


def run_own(script, args=(), **kwargs):
    """`run_in_process` of `script` with its own helpers, never ones imported earlier."""
    with own_helpers(Path(script).parent):
        return run_in_process(script, args, **kwargs)


STORY = "As a Lead,\nI want it,\nso that it works.\n"
SECTIONS = ("## Context\nWhy.\n\n## User Story\n" + STORY + "\n"
            "## Acceptance Criteria\n- **AC1** Given x, when y, then z.\n\n"
            "## Definition of Done\n- [ ] Tests pass.\n")


def plan_note(number, owns=None):
    if owns is None:
        text = f"`scripts/ticket-{number}.py`"
    elif owns.startswith("`"):
        text = owns
    else:
        text = f"`{owns}`"
    return f"## Plan note\n- **Owns**: {text}\n"


def ticket_body(number, sections=SECTIONS, owns=None):
    return f"**Ticket branch**: `feat/ticket-9.{number}-thing`\n\n{sections}\n{plan_note(number, owns)}"


TABLE_HEAD = "| Ticket | Issues | Kind | Phases | Wave |\n|---|---|---|---|---|\n"


def tickets_table(rows):
    """A `## Tickets` table: one (phases, wave) pair per row."""
    lines = "".join(f"| 9.{i} Thing | #{i} | feat | {phases} | {wave} |\n"
                    for i, (phases, wave) in enumerate(rows, 1))
    return f"## Tickets\n{TABLE_HEAD}{lines}"


def sprint_body(table=None):
    if table is None:
        table = tickets_table([(3, 1), (2, 1), (1, "2 (after 9.1)")])
    return ("**Sprint branch**: `feat/sprint-9-thing`\n**Goal**: ship it\n\n" + table
            + "\nNotes.\n")


def issue(number, body, labels=(), state="open"):
    return {"number": number, "id": number * 1000 + 7, "state": state, "body": body,
            "labels": [{"name": name} for name in labels]}


def listed_issues(body):
    """The issue numbers in the `Issues` column of a `tickets_table` in `body`."""
    return [int(n) for n in re.findall(r"^\|[^|\n]*\|\s*#(\d+)", body or "", re.MULTILINE)]


MILESTONE = {"number": 3, "title": "M03 — Sprint work (v0.3.0)"}


def reported(number, milestone=None, state="open"):
    """A reported issue a ticket resolves, as the REST API returns it."""
    return {"number": number, "id": number * 1000 + 7, "state": state, "body": "A bug.\n",
            "labels": [], "repository_url": f"https://api.github.com/repos/{REPO}",
            "milestone": milestone}


class PreflightCase(unittest.TestCase):
    """A copy of the scripts with its own config and a fake `gh`."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.tmp)
        self.tool = self.tmp / "tool"
        (self.tool / "scripts").mkdir(parents=True)
        for name in SCRIPTS:
            shutil.copy(REPO_ROOT / "scripts" / name, self.tool / "scripts" / name)
        shutil.copytree(REPO_ROOT / "scripts" / "lib", self.tool / "scripts" / "lib")
        (self.tool / ".agents").mkdir()
        self.configure()
        (self.tmp / "bin").mkdir()
        write_python_fake(self.tmp / "bin" / "gh", FAKE_GH)
        self.state_file = self.tmp / "state.json"
        self.log = self.tmp / "gh.log"
        self.log.write_text("")
        # The checkout the preflight runs in: agents_clean.py --check judges its worktrees.
        self.checkout = self.tmp / "checkout"
        self.git("init", "-q", "-b", "main", str(self.checkout), cwd=self.tmp)
        (self.checkout / "README.md").write_text("readme\n")
        self.git("add", "README.md")
        self.git("commit", "-q", "-m", "add README.md")
        self.git("branch", "dev")

    def git(self, *args, cwd=None):
        return subprocess.run(["git", *args], cwd=cwd or self.checkout,
                              env={**os.environ, **GIT_ENV}, capture_output=True, text=True,
                              check=True).stdout

    def configure(self, **config):
        config = {"github_repo": REPO, "delivery_mode": "delegated",
                  "max_parallel_implementers": 3, **config}
        (self.tool / ".agents" / "config.json").write_text(json.dumps(config))

    def given(self, sprint=None, tickets=None, fail=(), others=(), unlinked=()):
        """Sprint #10 with tickets #1, #2, #3 by default; `tickets` replaces them. `others` are
        issues outside the sprint, such as the reported issues a ticket resolves. Each ticket is
        a sub-issue of the sprint unless `unlinked` names it; an issue the `## Tickets` table
        lists that is in neither `tickets` nor `others` is a closed (merged) sub-issue."""
        sprint = sprint or issue(10, sprint_body(), labels=("sprint",))
        if tickets is None:
            tickets = [issue(n, ticket_body(n)) for n in (1, 2, 3)]
        known = {i["number"] for i in (*tickets, *others)}
        merged = [issue(n, ticket_body(n), state="closed")
                  for n in listed_issues(sprint["body"]) if n not in known]
        issues = {str(i["number"]): i for i in (sprint, *tickets, *merged, *others)}
        linked = [str(t["number"]) for t in (*tickets, *merged) if t["number"] not in unlinked]
        state = {"repo": REPO, "issues": issues, "links": {str(sprint["number"]): linked},
                 "fail": [str(n) for n in fail]}
        self.state_file.write_text(json.dumps(state))

    def env(self):
        return {**os.environ, **GIT_ENV,
                "PATH": f"{self.tmp / 'bin'}{os.pathsep}{os.environ['PATH']}",
                "GIT_CEILING_DIRECTORIES": str(self.tmp),
                "FAKE_GH_STATE": str(self.state_file), "FAKE_GH_LOG": str(self.log)}

    def calls(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()]


class SprintPreflightTest(PreflightCase):
    def preflight(self, *args, in_process=True, cwd=None):
        script = self.tool / "scripts" / "sprint_preflight.py"
        cwd = cwd or self.checkout
        if in_process:
            return run_own(script, args, env=self.env(), cwd=cwd)
        return subprocess.run([sys.executable, str(script), *args], env=self.env(), cwd=cwd,
                              capture_output=True, text=True, timeout=60, check=False)

    def assertFails(self, result, *texts):
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        for text in texts:
            self.assertIn(text, result.stderr)

    # --- a passing sprint ----------------------------------------------------------------

    def test_a_sprint_that_passes_every_check_exits_0(self):
        self.given()
        result = self.preflight("10", in_process=False)  # a real interpreter, end to end
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("6 phases", result.stdout)
        self.assertEqual(result.stderr, "")

    def test_it_only_reads(self):
        self.given()
        self.assertEqual(self.preflight("10").returncode, 0)
        for call in self.calls():
            self.assertTrue(call[:2] == ["repo", "view"] or call[0] == "api", call)
            self.assertNotIn("-X", call)

    # --- approval ------------------------------------------------------------------------

    def test_a_sprint_without_the_sprint_label_fails(self):
        self.given(sprint=issue(10, sprint_body(), labels=()))
        result = self.preflight("10")
        self.assertFails(result, "sprint #10", "`sprint`", "`agile-workflow` Section 3",
                         "`project_sync.py`")

    def test_a_sprint_without_the_sprint_label_fails_across_all_delivery_modes(self):
        for mode in ("delegated", "supervised", "prototype"):
            with self.subTest(mode=mode):
                self.configure(delivery_mode=mode)
                self.given(sprint=issue(10, sprint_body(), labels=("feat",)))
                result = self.preflight("10")
                self.assertFails(result, "sprint #10", "`sprint`")

    def test_a_sprint_with_the_sprint_label_passes(self):
        self.given(sprint=issue(10, sprint_body(), labels=("sprint",)))
        self.assertEqual(self.preflight("10").returncode, 0)

    def test_a_proposed_sprint_fails_in_delegated_mode(self):
        self.given(sprint=issue(10, sprint_body(), labels=("sprint", "proposed")))
        self.assertFails(self.preflight("10"), "sprint #10", "`proposed`")

    def test_a_proposed_ticket_fails_in_delegated_mode(self):
        self.given(tickets=[issue(1, ticket_body(1), labels=("proposed",)),
                            issue(2, ticket_body(2)), issue(3, ticket_body(3))])
        self.assertFails(self.preflight("10"), "#1", "`proposed`")

    def test_proposed_is_not_checked_in_supervised_or_prototype_mode(self):
        for mode in ("supervised", "prototype"):
            with self.subTest(mode=mode):
                self.configure(delivery_mode=mode)
                self.given(sprint=issue(10, sprint_body(), labels=("sprint", "proposed")),
                           tickets=[issue(1, ticket_body(1), labels=("proposed",))])
                self.assertEqual(self.preflight("10").returncode, 0)

    def test_the_other_checks_still_run_in_supervised_and_prototype_mode(self):
        for mode in ("supervised", "prototype"):
            with self.subTest(mode=mode):
                self.configure(delivery_mode=mode)
                self.given(tickets=[issue(1, ticket_body(1, "## Context\n"))])
                self.assertFails(self.preflight("10"), "#1", "## User Story")

    # --- ticket sections -----------------------------------------------------------------

    def test_a_ticket_without_a_user_story_fails(self):
        body = ticket_body(2, SECTIONS.replace("## User Story", "## Story"))
        self.given(tickets=[issue(1, ticket_body(1)), issue(2, body)])
        result = self.preflight("10")
        self.assertFails(result, "#2", "## User Story")
        self.assertNotIn("#1:", result.stderr)

    def test_a_heading_only_inside_a_code_fence_does_not_count(self):
        for fence in ("```", "~~~"):
            with self.subTest(fence=fence):
                sections = SECTIONS.replace(
                    "## User Story\n", f"{fence}markdown\n## User Story\n{fence}\n")
                self.given(tickets=[issue(1, ticket_body(1, sections))])
                self.assertFails(self.preflight("10"), "#1", "## User Story")

    def test_each_missing_section_is_named(self):
        self.given(tickets=[issue(1, ticket_body(1, "## Context\nOnly context.\n"))])
        self.assertFails(self.preflight("10"), "## User Story", "## Acceptance Criteria",
                         "## Definition of Done")

    # --- user story shape ----------------------------------------------------------------

    def story_ticket(self, story):
        return issue(1, ticket_body(1, SECTIONS.replace(STORY, story)))

    def test_a_one_line_user_story_fails_naming_the_ticket_and_the_shape(self):
        self.given(tickets=[self.story_ticket("As a Lead, I want it, so that it works.\n"),
                            issue(2, ticket_body(2))])
        result = self.preflight("10")
        self.assertFails(result, "#1", "## User Story", "As a <role>,", "I want <capability>,",
                         "so that <outcome / value>.", "`agile-workflow` Section 1")
        self.assertNotIn("#2:", result.stderr)

    def test_a_fenced_user_story_fails(self):
        for fence in ("```", "~~~"):
            with self.subTest(fence=fence):
                self.given(tickets=[self.story_ticket(f"{fence}markdown\n{STORY}{fence}\n")])
                self.assertFails(self.preflight("10"), "#1", "As a <role>,")

    def test_a_malformed_user_story_fails(self):
        stories = {
            "no comma after the role": "As a Lead\nI want it,\nso that it works.\n",
            "no comma after the capability": "As a Lead,\nI want it\nso that it works.\n",
            "a role without an article": "As Lead,\nI want it,\nso that it works.\n",
            "a capital So that": "As a Lead,\nI want it,\nSo that it works.\n",
            "a fourth line": "As a Lead,\nI want it,\nso that it works.\nAnd more.\n",
            "two lines": "As a Lead,\nI want it, so that it works.\n",
            "a blank line inside": "As a Lead,\n\nI want it,\nso that it works.\n",
            "the lines out of order": "I want it,\nAs a Lead,\nso that it works.\n",
            "an empty section": "",
        }
        for name, story in stories.items():
            with self.subTest(name):
                self.given(tickets=[self.story_ticket(story)])
                self.assertFails(self.preflight("10"), "#1", "As a <role>,")

    def test_well_formed_user_stories_pass(self):
        stories = (
            "As the maintainer reading a sprint's tickets,\nI want it,\nso that it works.\n",
            "As an Integrator,\nI want it,\nso that it works.\n",
            "As a Lead,  \nI want it, and more,\t\nso that it works.  \n",
            "\nAs a Lead,\nI want it,\nso that it works.\n\n\n",
        )
        for story in stories:
            with self.subTest(story=story):
                self.given(tickets=[self.story_ticket(story)])
                result = self.preflight("10")
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_a_crlf_body_passes(self):
        body = ticket_body(1).replace("\n", "\r\n")
        self.given(tickets=[issue(1, body)])
        result = self.preflight("10")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_a_missing_user_story_is_named_once(self):
        body = ticket_body(1, SECTIONS.replace("## User Story", "## Story"))
        self.given(tickets=[issue(1, body)])
        result = self.preflight("10")
        self.assertFails(result, "#1", "## User Story")
        self.assertNotIn("As a <role>,", result.stderr)

    # --- acceptance criterion ids (#1163) --------------------------------------------------

    def criteria_ticket(self, number, criteria):
        sections = SECTIONS.replace("- **AC1** Given x, when y, then z.\n", criteria)
        return issue(number, ticket_body(number, sections))

    def test_a_criterion_without_an_id_fails_naming_the_ticket_the_criterion_and_the_fix(self):
        self.given(tickets=[self.criteria_ticket(1, "- **AC1** Given x.\n- [ ] Given y, then z.\n"),
                            issue(2, ticket_body(2))])
        result = self.preflight("10")
        self.assertFails(result, "#1:", "Given y, then z.", "`**AC<n>**`",
                         "`agile-workflow` Section 1")
        self.assertNotIn("#2:", result.stderr)

    def test_a_ticket_written_before_ids_is_named_in_one_message_with_the_hint_once(self):
        # #1327 AC4: one message names every item without an id, and the fix appears once.
        criteria = "- Given a, then b.\n- [ ] Given c, then d.\n- Given e, then f.\n"
        self.given(tickets=[self.criteria_ticket(1, criteria), issue(2, ticket_body(2))])
        result = self.preflight("10")
        self.assertFails(result, "Given a, then b.", "Given c, then d.", "Given e, then f.",
                         "`agile-workflow` Section 1")
        lines = [line for line in result.stderr.splitlines() if "#1:" in line]
        self.assertEqual(len(lines), 1, result.stderr)
        self.assertEqual(result.stderr.count("`agile-workflow` Section 1"), 1, result.stderr)
        self.assertEqual(result.stderr.count("add `**AC<n>**` ids"), 1, result.stderr)
        self.assertNotIn("#2:", result.stderr)

    def test_a_duplicated_id_fails_naming_the_ticket_the_id_and_the_fix(self):
        self.given(tickets=[self.criteria_ticket(1, "- **AC1** Given x.\n- **AC1** Given y.\n"),
                            issue(2, ticket_body(2))])
        result = self.preflight("10")
        self.assertFails(result, "#1:", "AC1", "`**AC<n>**`")
        self.assertNotIn("#2:", result.stderr)

    def test_criteria_that_all_carry_ids_pass(self):
        criteria = "- **AC1** Given x.\n- [ ] **AC2** (doc) Given y.\n- **AC3** Given z.\n"
        self.given(tickets=[self.criteria_ticket(1, criteria)])
        result = self.preflight("10")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_an_unnumbered_item_inside_a_code_fence_is_ignored(self):
        criteria = "- **AC1** Given x.\n```\n- Given an example, not a criterion.\n```\n"
        self.given(tickets=[self.criteria_ticket(1, criteria)])
        result = self.preflight("10")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_criteria_only_inside_a_code_fence_fail(self):
        criteria = "```\nGiven x\nWhen y\nThen z\n```\n"
        self.given(tickets=[self.criteria_ticket(1, criteria)])
        self.assertFails(self.preflight("10"), "#1:", "no acceptance criterion", "`**AC<n>**`")

    def test_a_closed_ticket_without_ids_is_not_checked(self):
        sprint = issue(10, sprint_body(tickets_table([(1, 1), (1, 1)])), labels=("sprint",))
        closed = self.criteria_ticket(2, "- Given y.\n")
        closed["state"] = "closed"
        self.given(sprint=sprint, tickets=[issue(1, ticket_body(1)), closed])
        result = self.preflight("10")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_the_changelog_issue_needs_no_ids(self):
        changelog = issue(2, "**Ticket branch**: `docs/sprint-9-changelog`\n\n- Given y.\n")
        self.given(tickets=[issue(1, ticket_body(1)), changelog])
        result = self.preflight("10")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_a_ticket_without_its_branch_line_fails(self):
        self.given(tickets=[issue(1, "## Context\n\n" + SECTIONS)])
        self.assertFails(self.preflight("10"), "#1", "**Ticket branch**:")

    def test_a_resolves_line_after_the_branch_line_passes(self):
        """A ticket planned from a reported issue names it (#754)."""
        body = ticket_body(1).replace("\n\n", "\n**Resolves**: #747, #748\n\n", 1)
        self.given(tickets=[issue(1, body), issue(2, ticket_body(2))])
        self.assertEqual(self.preflight("10").returncode, 0)

    def test_a_malformed_resolves_line_fails_and_names_the_ticket(self):
        body = ticket_body(2).replace("\n\n", "\n**Resolves**: 747\n\n", 1)
        self.given(tickets=[issue(1, ticket_body(1)), issue(2, body)])
        result = self.preflight("10")
        self.assertFails(result, "#2", "**Resolves**: #<n>")
        self.assertNotIn("#1:", result.stderr)

    def test_a_resolves_line_inside_a_code_fence_is_ignored(self):
        """A quoted template example is not the ticket's own line (#794)."""
        example = "```markdown\n**Resolves**: #<n>[, #<m>]\n```\n"
        self.given(tickets=[issue(1, ticket_body(1, SECTIONS + example)),
                            issue(2, ticket_body(2))])
        result = self.preflight("10")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_a_malformed_resolves_line_outside_a_fence_still_fails(self):
        body = ticket_body(2, SECTIONS + "~~~\n**Resolves**: #747\n~~~\n").replace(
            "\n\n", "\n**Resolves**: 747\n\n", 1)
        self.given(tickets=[issue(1, ticket_body(1)), issue(2, body)])
        self.assertFails(self.preflight("10"), "#2", "**Resolves**: #<n>")

    # --- the resolved issue's milestone (#935) -------------------------------------------

    def resolving(self, *resolved, sprint_milestone=MILESTONE, line="**Resolves**: #747",
                  state="open"):
        """Sprint #10 in `sprint_milestone`; ticket #1 resolves the issues on its `line`."""
        sprint = issue(10, sprint_body(), labels=("sprint",))
        sprint["milestone"] = sprint_milestone
        body = ticket_body(1).replace("\n\n", f"\n{line}\n\n", 1)
        self.given(sprint=sprint, tickets=[issue(1, body, state=state), issue(2, ticket_body(2))],
                   others=resolved)

    def test_a_resolved_issue_in_the_sprint_milestone_passes(self):
        self.resolving(reported(747, MILESTONE))
        result = self.preflight("10")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")

    def test_a_resolved_issue_without_a_milestone_fails_naming_both(self):
        self.resolving(reported(747, MILESTONE), reported(748),
                       line="**Resolves**: #747, #748")
        result = self.preflight("10")
        self.assertFails(result, "#1", "#748", "no milestone", "scripts/sprint_issues.py")
        self.assertNotIn("#747", result.stderr)

    def test_a_resolved_issue_in_another_milestone_is_reported_naming_both(self):
        """A warning, not a failure: the maintainer decides whether it moves (2026-11-27)."""
        self.resolving(reported(747, {"number": 5, "title": "M05 — Other (v0.5.0)"}))
        result = self.preflight("10")
        self.assertEqual(result.returncode, 0, result.stderr)
        line = next(line for line in result.stderr.splitlines() if "#747" in line)
        self.assertTrue(line.startswith("Warning:"), line)
        for text in ("#1", "M05 — Other (v0.5.0)", MILESTONE["title"]):
            self.assertIn(text, line)

    def test_a_closed_resolved_issue_is_not_checked(self):
        self.resolving(reported(747, state="closed"))
        result = self.preflight("10")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_a_resolved_issue_in_another_repository_is_not_checked(self):
        moved = reported(747)
        moved["repository_url"] = "https://api.github.com/repos/acme/elsewhere"
        self.resolving(moved)
        result = self.preflight("10")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("acme/elsewhere", result.stdout)

    def test_a_failed_gh_call_on_a_resolved_issue_fails_naming_both(self):
        self.resolving(reported(747))
        state = json.loads(self.state_file.read_text())
        state["fail"] = ["747"]
        self.state_file.write_text(json.dumps(state))
        self.assertFails(self.preflight("10"), "#1", "#747", "502")

    def test_a_sprint_without_milestone_does_not_read_resolved_issues(self):
        self.resolving(reported(747), sprint_milestone=None)
        self.assertEqual(self.preflight("10").returncode, 0)
        self.assertFalse(any(f"repos/{REPO}/issues/747" in call for call in self.calls()))

    def test_a_closed_ticket_resolving_an_issue_without_milestone_passes(self):
        self.resolving(reported(747), state="closed")
        self.assertEqual(self.preflight("10").returncode, 0)

    def test_a_closed_ticket_is_not_checked(self):
        self.given(tickets=[issue(1, ticket_body(1)), issue(2, "no sections", state="closed")])
        self.assertEqual(self.preflight("10").returncode, 0)

    def test_the_changelog_and_release_issues_need_no_ticket_sections(self):
        changelog = issue(4, "**Ticket branch**: `docs/sprint-9-changelog`\n\nCopy entries.\n")
        release = issue(5, "**Ticket branch**: `chore/release-1.2.0`\n\nRelease.\n")
        self.given(tickets=[issue(1, ticket_body(1)), changelog, release])
        self.assertEqual(self.preflight("10").returncode, 0)

    def test_a_sprint_without_tickets_fails(self):
        self.given(tickets=[])
        self.assertFails(self.preflight("10"), "no open ticket")

    # --- the `## Tickets` table against the sub-issues (#1124) ----------------------------

    def test_a_listed_open_ticket_that_is_not_a_sub_issue_fails_naming_the_fix(self):
        self.given(unlinked=(3,))
        result = self.preflight("10")
        self.assertFails(result, "#3", "not a sub-issue of sprint #10",
                         "python3 scripts/sprint_issues.py --apply 10 3")
        self.assertNotIn("#1:", result.stderr)

    def test_a_listed_unlinked_proposed_ticket_fails_even_in_supervised_mode(self):
        """The approval gate never saw it, so the link is checked in every mode."""
        for mode in ("delegated", "supervised", "prototype"):
            with self.subTest(mode=mode):
                self.configure(delivery_mode=mode)
                self.given(tickets=[issue(1, ticket_body(1)),
                                    issue(2, ticket_body(2), labels=("proposed",))],
                           unlinked=(2,))
                self.assertFails(self.preflight("10"), "#2", "not a sub-issue")

    def test_a_listed_closed_issue_that_is_not_a_sub_issue_passes(self):
        self.given(tickets=[issue(1, ticket_body(1)), issue(2, ticket_body(2)),
                            issue(3, ticket_body(3), state="closed")], unlinked=(3,))
        result = self.preflight("10")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_a_listed_issue_that_cannot_be_read_fails_naming_it(self):
        self.given(unlinked=(3,), fail=(3,))
        self.assertFails(self.preflight("10"), "#3", "502")

    def test_every_issue_in_an_issues_cell_is_checked(self):
        table = tickets_table([(1, 1), (1, 1)]).replace("| #2 |", "| #2, #4 |")
        self.given(sprint=issue(10, sprint_body(table), labels=("sprint",)),
                   tickets=[issue(1, ticket_body(1)), issue(2, ticket_body(2))],
                   others=[issue(4, ticket_body(4))])
        self.assertFails(self.preflight("10"), "#4", "not a sub-issue",
                         "sprint_issues.py --apply 10 4")

    def test_an_issue_in_the_wave_column_is_not_a_listed_ticket(self):
        table = tickets_table([(1, 1), (1, "2 (after #7)")])
        self.given(sprint=issue(10, sprint_body(table), labels=("sprint",)),
                   tickets=[issue(1, ticket_body(1)), issue(2, ticket_body(2))],
                   others=[issue(7, ticket_body(7))])
        result = self.preflight("10")
        self.assertEqual(result.returncode, 0, result.stderr)

    # --- an open sub-issue the `## Tickets` table does not list (#1336) --------------------

    def test_an_open_sub_issue_the_table_does_not_list_fails_naming_the_unlink(self):
        self.given(tickets=[issue(n, ticket_body(n)) for n in (1, 2, 3, 4)])
        result = self.preflight("10")
        self.assertFails(result, "#4", "## Tickets",
                         "python3 scripts/sprint_issues.py --apply --unlink 10 4")
        self.assertNotIn("--unlink 10 1", result.stderr)

    def test_an_unlisted_sub_issue_fails_in_every_mode(self):
        for mode in ("delegated", "supervised", "prototype"):
            with self.subTest(mode=mode):
                self.configure(delivery_mode=mode)
                self.given(tickets=[*(issue(n, ticket_body(n)) for n in (1, 2, 3)),
                                    issue(4, ticket_body(4), labels=("proposed",))])
                self.assertFails(self.preflight("10"), "#4", "--unlink 10 4")

    def test_a_closed_unlisted_sub_issue_passes(self):
        self.given(tickets=[*(issue(n, ticket_body(n)) for n in (1, 2, 3)),
                            issue(4, ticket_body(4), state="closed")])
        result = self.preflight("10")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_the_changelog_and_release_issues_need_no_row(self):
        changelog = issue(4, "**Ticket branch**: `docs/sprint-9-changelog`\n\nCopy entries.\n")
        release = issue(5, "**Ticket branch**: `chore/release-1.2.0`\n\nRelease.\n")
        self.given(tickets=[*(issue(n, ticket_body(n)) for n in (1, 2, 3)), changelog,
                            release])
        result = self.preflight("10")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("--unlink", result.stderr)

    def test_a_missing_table_names_no_unlisted_sub_issue(self):
        self.given(sprint=issue(10, sprint_body("No table.\n"), labels=("sprint",)))
        result = self.preflight("10")
        self.assertFails(result, "## Tickets")
        self.assertNotIn("--unlink", result.stderr)

    def in_milestone(self, *extra, unlinked=(), table=None):
        """Sprint #10 in MILESTONE, its tickets linked, and `extra` issues outside its table."""
        sprint = issue(10, sprint_body(table), labels=("sprint",))
        sprint["milestone"] = MILESTONE
        tickets = [issue(n, ticket_body(n)) for n in (1, 2, 3)]
        for item in (sprint, *tickets, *extra):
            item.setdefault("milestone", MILESTONE)
        self.given(sprint=sprint, tickets=tickets, others=extra, unlinked=unlinked)

    def test_an_unlisted_parentless_ticket_of_the_sprint_warns(self):
        self.in_milestone(issue(4, ticket_body(4)))
        result = self.preflight("10")
        self.assertEqual(result.returncode, 0, result.stderr)
        line = next(line for line in result.stderr.splitlines() if "#4" in line)
        self.assertTrue(line.startswith("Warning:"), line)
        for text in ("feat/ticket-9.4-thing", "## Tickets", "template ADR 0017"):
            self.assertIn(text, line)

    def test_unlisted_issues_that_do_not_fit_the_sprint_do_not_warn(self):
        parented = issue(4, ticket_body(4))
        parented["parent_issue_url"] = f"https://api.github.com/repos/{REPO}/issues/20"
        other_sprint = issue(5, ticket_body(5).replace("9.5", "8.5"))
        no_branch = issue(6, "A bug.\n")
        other_sprint_issue = issue(11, sprint_body(), labels=("sprint",))
        closed = issue(12, ticket_body(12), state="closed")
        full = tickets_table([(3, 1), (3, 1), (3, 2)])  # no capacity left for #5 (#1336)
        self.in_milestone(parented, other_sprint, no_branch, other_sprint_issue, closed,
                          table=full)
        result = self.preflight("10")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")

    def test_a_listed_unlinked_ticket_fails_without_a_second_warning(self):
        self.in_milestone(unlinked=(3,))
        result = self.preflight("10")
        self.assertFails(result, "#3", "not a sub-issue")
        self.assertNotIn("Warning:", result.stderr)

    def test_a_failed_milestone_listing_fails(self):
        self.in_milestone()
        state = json.loads(self.state_file.read_text())
        state["fail"] = ["list"]
        self.state_file.write_text(json.dumps(state))
        self.assertFails(self.preflight("10"), "milestone", "502")

    def test_a_sprint_without_milestone_lists_no_milestone_issues(self):
        self.given()
        self.assertEqual(self.preflight("10").returncode, 0)
        self.assertFalse(any("?" in arg for call in self.calls() for arg in call))

    # --- capacity ------------------------------------------------------------------------

    def test_phases_totalling_10_fail(self):
        table = tickets_table([(3, 1), (3, 1), (3, 2), (1, 2)])
        self.given(sprint=issue(10, sprint_body(table), labels=("sprint",)))
        self.assertFails(self.preflight("10"), "10 phases", "9")

    def test_phases_totalling_9_pass(self):
        table = tickets_table([(3, 1), (3, 1), (3, 2)])
        self.given(sprint=issue(10, sprint_body(table), labels=("sprint",)))
        self.assertEqual(self.preflight("10").returncode, 0)

    def test_half_phases_are_added_exactly(self):
        # #1343 AC1: `1.5` counted as 1, so 1.5 + 3 + 3.5 printed 7 phases.
        table = tickets_table([(1.5, 1), (3, 1), (3.5, 2)])
        self.given(sprint=issue(10, sprint_body(table), labels=("sprint",)))
        result = self.preflight("10")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(", 8 phases.", result.stdout)
        warned = [line for line in result.stderr.splitlines() if line.startswith("Warning:")]
        self.assertEqual(len(warned), 1, result.stderr)
        self.assertIn("plans 3.5 phases", warned[0])

    def test_a_half_phase_total_keeps_its_decimal(self):
        # #1343 AC1: `0.5` counted as 0; a note after the number is not read.
        table = tickets_table([(1.5, 1), (0.5, 1), ("3 (about 2.5)", 2), (2.5, 2)])
        self.given(sprint=issue(10, sprint_body(table), labels=("sprint",)),
                   tickets=[issue(n, ticket_body(n)) for n in (1, 2, 3, 4)])
        result = self.preflight("10")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(", 7.5 phases.", result.stdout)

    def test_half_phases_totalling_9_point_5_fail(self):
        # #1343 AC2: the capacity rule compares the exact total, not the whole phases.
        table = tickets_table([(3, 1), (3, 1), (3.5, 2)])
        self.given(sprint=issue(10, sprint_body(table), labels=("sprint",)))
        self.assertFails(self.preflight("10"), "totals 9.5 phases", "capacity of 9")

    # --- capacity warnings (#1336)--------------------------------------------------------

    def warnings(self, result):
        return [line for line in result.stderr.splitlines() if line.startswith("Warning:")]

    def test_a_row_above_3_phases_warns_naming_it_and_passes(self):
        """One issue may be planned as two tickets in one row (82.1 and 82.1b): warn only."""
        table = tickets_table([(5, 1), (2, 1), (1, "2 (after 9.1)")])
        self.given(sprint=issue(10, sprint_body(table), labels=("sprint",)))
        result = self.preflight("10")
        self.assertEqual(result.returncode, 0, result.stderr)
        warned = self.warnings(result)
        self.assertEqual(len(warned), 1, result.stderr)
        for text in ("9.1 Thing", "5 phases", "3", "`agile-workflow` Section 2"):
            self.assertIn(text, warned[0])

    def test_rows_of_3_phases_or_fewer_do_not_warn(self):
        self.given(sprint=issue(10, sprint_body(tickets_table([(3, 1), (3, 1), (3, 2)])),
                                labels=("sprint",)))
        result = self.preflight("10")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")

    def backlog(self, number, phases=None, labels=(), sprint_number=8):
        """An open ticket of MILESTONE planned for another sprint, with no parent."""
        body = ticket_body(number).replace(f"9.{number}", f"{sprint_number}.{number}")
        if phases:
            body += f"- {phases} phases.\n"
        return issue(number, body, labels=labels)

    def test_a_sprint_under_capacity_by_2_names_an_approved_ticket_that_fits(self):
        self.in_milestone(self.backlog(5))  # the table totals 6 phases
        result = self.preflight("10")
        self.assertEqual(result.returncode, 0, result.stderr)
        warned = self.warnings(result)
        self.assertEqual(len(warned), 1, result.stderr)
        for text in ("#5", "6 phases", "9", "sprint_issues.py --apply 10 5"):
            self.assertIn(text, warned[0])

    def test_a_candidate_that_states_more_phases_than_the_gap_is_not_named(self):
        table = tickets_table([(3, 1), (3, 1), (1, 2)])  # 7 phases: 2 left
        self.in_milestone(self.backlog(5, phases="Three"), self.backlog(6, phases="Two"),
                          table=table)
        result = self.preflight("10")
        self.assertEqual(result.returncode, 0, result.stderr)
        warned = self.warnings(result)
        self.assertEqual(len(warned), 1, result.stderr)
        self.assertIn("#6 (2 phases)", warned[0])
        self.assertNotIn("#5", warned[0])

    def test_no_candidate_is_named_within_1_phase_of_capacity(self):
        table = tickets_table([(3, 1), (3, 1), (2, 2)])  # 8 phases
        self.in_milestone(self.backlog(5, phases="One"), table=table)
        result = self.preflight("10")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")

    def test_proposed_parented_closed_and_non_ticket_issues_are_not_candidates(self):
        parented = self.backlog(5)
        parented["parent_issue_url"] = f"https://api.github.com/repos/{REPO}/issues/20"
        closed = self.backlog(7)
        closed["state"] = "closed"
        self.in_milestone(parented, self.backlog(6, labels=("proposed",)), closed,
                          issue(8, "A bug.\n"), issue(11, sprint_body(), labels=("sprint",)))
        result = self.preflight("10")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")

    def test_a_failed_candidate_listing_only_warns(self):
        self.in_milestone(self.backlog(5))
        state = json.loads(self.state_file.read_text())
        state["fail"] = ["list"]
        self.state_file.write_text(json.dumps(state))
        result = self.preflight("10")
        self.assertIn("Warning:", result.stderr)
        self.assertIn("502", "\n".join(self.warnings(result)))

    def test_a_wave_above_max_parallel_implementers_fails(self):
        table = tickets_table([(1, 1), (1, 1), (1, 1), (1, "1"), (1, "2 (after 9.1)")])
        self.given(sprint=issue(10, sprint_body(table), labels=("sprint",)))
        result = self.preflight("10")
        self.assertFails(result, "wave 1", "4 tickets", "max_parallel_implementers")
        self.assertNotIn("wave 2", result.stderr)

    def test_the_wave_limit_follows_the_config(self):
        self.configure(max_parallel_implementers=2)
        self.given()  # wave 1 holds two tickets
        self.assertEqual(self.preflight("10").returncode, 0)
        self.configure(max_parallel_implementers=1)
        self.assertFails(self.preflight("10"), "wave 1", "2 tickets")

    def test_a_missing_tickets_table_fails(self):
        self.given(sprint=issue(10, sprint_body("No table.\n"), labels=("sprint",)))
        self.assertFails(self.preflight("10"), "## Tickets")

    def test_a_tickets_table_only_inside_a_code_fence_does_not_count(self):
        fenced = "```markdown\n" + tickets_table([(1, 1)]) + "```\n"
        self.given(sprint=issue(10, sprint_body(fenced), labels=("sprint",)))
        self.assertFails(self.preflight("10"), "## Tickets")

    def test_a_missing_column_is_named(self):
        for column in ("Phases", "Wave"):
            with self.subTest(column=column):
                table = tickets_table([(1, 1)]).replace(f"| {column} |", "| Notes |", 1)
                self.given(sprint=issue(10, sprint_body(table), labels=("sprint",)))
                self.assertFails(self.preflight("10"), f"`{column}` column")

    def test_a_table_without_an_issues_column_fails_naming_it(self):
        # #1343 AC3: a header of `Issue` skipped the same-wave ownership check without a word.
        overlap = "scripts/collision.py"
        table = tickets_table([(1, 1), (1, 1)]).replace("| Issues |", "| Issue |", 1)
        self.given(sprint=issue(10, sprint_body(table), labels=("sprint",)),
                   tickets=[issue(n, ticket_body(n, owns=overlap)) for n in (1, 2)])
        self.assertFails(self.preflight("10"), "the `## Tickets` table has no `Issues` column")

    def test_a_row_without_an_issue_fails_naming_it(self):
        # #1343 AC4: such a row was left out of the same-wave ownership check.
        table = tickets_table([(1, 1), (1, 1), (1, 2)]).replace("| #3 |", "| tbd |", 1)
        self.given(sprint=issue(10, sprint_body(table), labels=("sprint",)),
                   tickets=[issue(n, ticket_body(n)) for n in (1, 2)])
        self.assertFails(self.preflight("10"), "row '9.3 Thing'", "`Issues` column")

    def test_a_row_without_a_number_is_named(self):
        table = tickets_table([(1, 1), ("?", 1)])
        self.given(sprint=issue(10, sprint_body(table), labels=("sprint",)))
        self.assertFails(self.preflight("10"), "9.2", "Phases")

    def test_an_invalid_max_parallel_implementers_fails(self):
        self.configure(max_parallel_implementers=0)
        self.given()
        self.assertFails(self.preflight("10"), "max_parallel_implementers")

    # --- leftovers of agent work (#744, #750) ---------------------------------------------

    def test_leftovers_of_agent_work_fail_and_are_named_with_their_cleanup(self):
        self.given()
        self.git("branch", "worktree-agent-old", "dev")  # its worktree was removed by hand
        stray = self.checkout / ".claude" / "worktrees" / "agent-stray"
        stray.mkdir(parents=True)

        result = self.preflight("10", in_process=False)  # a real interpreter, end to end

        self.assertFails(result, "worktree-agent-old", "python3 scripts/agents_clean.py --apply",
                         str(stray), "not a registered worktree")
        self.assertIn("worktree-agent-old", self.git("branch", "--list", "worktree-agent-old"))
        self.assertTrue(stray.is_dir())

    def test_a_clean_checkout_passes_the_leftover_check(self):
        self.given()
        result = self.preflight("10")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("agents_clean", result.stderr)

    def test_ephemeral_draft_files_fail_the_preflight(self):
        self.given()
        draft = self.checkout / "docs" / "drafts" / "prs" / "pr_9.1.md"
        draft.parent.mkdir(parents=True, exist_ok=True)
        draft.write_text("body\n")

        result = self.preflight("10", in_process=False)

        self.assertFails(result, "docs/drafts/prs/pr_9.1.md", "python3 scripts/agents_clean.py --apply")

    def test_stale_verdict_files_fail_the_preflight(self):
        self.given()
        verdict = self.checkout / "docs" / "tasks" / "ticket-9.1-verdict.txt"
        verdict.parent.mkdir(parents=True, exist_ok=True)
        verdict.write_text("APPROVE\n")

        result = self.preflight("10", in_process=False)

        self.assertFails(result, "docs/tasks/ticket-9.1-verdict.txt", "python3 scripts/agents_clean.py --apply")

    def test_a_failed_leftover_check_fails_the_preflight(self):
        self.given()
        outside = self.tmp / "not-a-repository"
        outside.mkdir()
        self.assertFails(self.preflight("10", cwd=outside), "agents_clean.py --check")

    # --- merged ticket heads of earlier sprints on origin (#1317) -------------------------

    EARLIER = "feat/sprint-7-old"  # sprint #70's branch; sprint #10 is sprint 9
    DELETE_70 = "`python3 scripts/agents_clean.py --remote --delete --sprint 70`"

    def origin_with(self, *branches):
        """A bare origin holding each branch at the checkout's tip; return that tip."""
        remote = self.tmp / "origin.git"
        bare_push_target(remote, env={**os.environ, **GIT_ENV})
        self.git("remote", "add", "origin", str(remote))
        self.git("push", "-q", "origin", *(f"HEAD:refs/heads/{name}" for name in branches))
        return self.git("rev-parse", "HEAD").strip()

    def serve(self, pulls, fail_pulls=(), fail=()):
        """Serve `gh pr list --head <branch>` from `pulls`; fail it for `fail_pulls`."""
        state = json.loads(self.state_file.read_text())
        state.update(pulls=pulls, fail_pulls=list(fail_pulls))
        state["fail"] = state["fail"] + list(fail)
        self.state_file.write_text(json.dumps(state))

    @staticmethod
    def pull(number, tip, base, state="MERGED"):
        return [{"number": number, "state": state, "headRefOid": tip, "baseRefName": base,
                 "mergeCommit": {"oid": f"{number:0>40}"} if state == "MERGED" else None}]

    def given_earlier_sprint(self):
        """Sprint #10 (sprint 9) and the closed sprint #70 (sprint 7) it follows."""
        old = issue(70, f"**Sprint branch**: `{self.EARLIER}`\n**Goal**: old\n",
                    labels=("sprint",), state="closed")
        self.given(others=(old,))

    def pr_list_calls(self):
        return [call for call in self.calls() if call[:2] == ["pr", "list"]]

    def heads_on_origin(self):
        return self.git("ls-remote", "--heads", "origin")

    def test_merged_heads_of_an_earlier_sprint_warn_and_name_the_delete_command(self):
        self.given_earlier_sprint()
        tip = self.origin_with("feat/ticket-7.1-thing", "feat/ticket-7.2-thing",
                               "docs/sprint-7-changelog", "feat/ticket-9.1-thing", self.EARLIER)
        self.serve({"feat/ticket-7.1-thing": self.pull(71, tip, self.EARLIER),
                    "feat/ticket-7.2-thing": self.pull(72, tip, self.EARLIER, state="OPEN"),
                    "docs/sprint-7-changelog": self.pull(79, tip, self.EARLIER),
                    "feat/ticket-9.1-thing": self.pull(91, tip, "feat/sprint-9-thing")})
        before = self.heads_on_origin()

        result = self.preflight("10", in_process=False)  # a real interpreter, end to end

        self.assertEqual(result.returncode, 0, result.stderr)  # a warning, never a failure
        self.assertNotIn("Error:", result.stderr)
        warning = [line for line in result.stderr.splitlines() if self.DELETE_70 in line]
        self.assertEqual(len(warning), 1, result.stderr)
        self.assertTrue(warning[0].startswith("Warning: "), warning[0])
        for text in ("feat/ticket-7.1-thing", "docs/sprint-7-changelog", self.EARLIER):
            self.assertIn(text, warning[0])
        # The Lead runs the delete, the maintainer confirms it at the policy's ask prompt
        # (`agent-delivery` Section 9, Remote ticket heads): the warning names the Lead.
        self.assertIn(f"the Lead deletes them with {self.DELETE_70}", warning[0])
        self.assertNotIn("the maintainer deletes", warning[0])
        self.assertIn("Remote ticket heads", warning[0])
        for text in ("feat/ticket-7.2-thing", "feat/ticket-9.1-thing"):
            self.assertNotIn(text, result.stderr)
        self.assertEqual(self.heads_on_origin(), before)  # it deletes nothing
        for call in self.calls():  # it only reads
            self.assertTrue(call[:2] in (["repo", "view"], ["pr", "list"]) or call[0] == "api",
                            call)
            self.assertNotIn("-X", call)

    def given_earlier_head(self):
        """Sprint #70's merged head `feat/ticket-7.1-thing` still on origin."""
        self.given_earlier_sprint()
        tip = self.origin_with("feat/ticket-7.1-thing")
        self.serve({"feat/ticket-7.1-thing": self.pull(71, tip, self.EARLIER)})

    def earlier_warning(self, **config):
        """The one earlier-sprint warning of the merged head, under `config`."""
        self.configure(**config)
        result = self.preflight("10")
        self.assertEqual(result.returncode, 0, result.stderr)
        warning = [line for line in result.stderr.splitlines() if self.DELETE_70 in line]
        self.assertEqual(len(warning), 1, result.stderr)
        return warning[0]

    def test_under_ci_the_warning_names_the_workflow_and_the_fallbacks(self):
        # #1494 AC8: under remote_cleanup ci the sprint cleanup workflow deletes them when the
        # sprint PR merges; the sweep and the hand command are named only as fallbacks.
        self.given_earlier_head()
        warning = self.earlier_warning(remote_cleanup="ci")
        self.assertTrue(warning.startswith("Warning: "), warning)
        self.assertIn("feat/ticket-7.1-thing", warning)
        self.assertIn("deleted by CI when the maintainer merges the sprint PR", warning)
        self.assertIn("(remote_cleanup is ci: `.github/workflows/sprint-cleanup.yml`", warning)
        self.assertIn("only as fallbacks", warning)
        self.assertIn("`gh workflow run sprint-cleanup.yml -f delete=true`", warning)
        self.assertIn("Remote ticket heads", warning)
        self.assertLess(warning.index("deleted by CI"), warning.index("only as fallbacks"))
        self.assertLess(warning.index("only as fallbacks"), warning.index("gh workflow run"))
        self.assertLess(warning.index("only as fallbacks"), warning.index(self.DELETE_70))

    def test_under_per_pr_or_sprint_batch_the_warning_is_unchanged(self):
        self.given_earlier_head()
        unset = self.earlier_warning()
        self.assertIn(f"the Lead deletes them with {self.DELETE_70}", unset)
        self.assertNotIn("CI", unset)
        for value in ("per_pr", "sprint_batch"):
            with self.subTest(remote_cleanup=value):
                self.assertEqual(self.earlier_warning(remote_cleanup=value), unset)

    def test_heads_of_this_sprint_only_or_no_origin_warn_nothing(self):
        self.given_earlier_sprint()
        result = self.preflight("10")  # no origin: nothing to list
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        tip = self.origin_with("feat/ticket-9.1-thing", "feat/ticket-9.2-thing")
        self.serve({"feat/ticket-9.1-thing": self.pull(91, tip, "feat/sprint-9-thing")})
        result = self.preflight("10")
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        self.assertEqual(self.pr_list_calls(), [])

    def test_a_listing_error_warns_and_never_fails_the_preflight(self):
        self.given_earlier_sprint()
        tip = self.origin_with("feat/ticket-7.1-thing", "feat/ticket-7.2-thing")
        pulls = {name: self.pull(70 + n, tip, self.EARLIER)
                 for n, name in enumerate(("feat/ticket-7.1-thing", "feat/ticket-7.2-thing"), 1)}
        cases = {
            "gh cannot judge a head": dict(fail_pulls=("feat/ticket-7.2-thing",)),
            "gh cannot list the sprint issues": dict(fail=("sprints",)),
        }
        for case, failing in cases.items():
            with self.subTest(case=case):
                self.given_earlier_sprint()
                self.serve(pulls, **failing)
                result = self.preflight("10")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertNotIn("Error:", result.stderr)
                self.assertIn("Warning: ", result.stderr)
                self.assertIn("feat/ticket-7.1-thing", result.stderr)
                self.assertIn("python3 scripts/agents_clean.py --remote", result.stderr)
        with self.subTest(case="origin cannot be read"):
            self.given_earlier_sprint()
            self.git("remote", "set-url", "origin", str(self.tmp / "missing.git"))
            self.log.write_text("")
            result = self.preflight("10")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertNotIn("Error:", result.stderr)
            self.assertIn("Warning: ", result.stderr)
            self.assertIn("origin", result.stderr)
            self.assertEqual(self.pr_list_calls(), [])

    def test_a_stalled_origin_listing_is_bounded_and_only_warns(self):
        """The heads listing runs `git ls-remote` with a timeout and no terminal prompt, as
        `remote_tips` does; a timeout ends as the listing-error warning, never a failure. A fake
        `subprocess.run` stands in for the stalled origin: no network."""
        self.given_earlier_sprint()
        self.origin_with("feat/ticket-7.1-thing")
        driver = textwrap.dedent(f'''\
            import json, subprocess, sys
            sys.path.insert(0, {str(self.tool / "scripts")!r})
            import agents_clean, sprint_preflight
            seen, real = [], subprocess.run
            def run(args, *rest, **options):
                if list(args[:2]) == ["git", "ls-remote"]:
                    env = options.get("env") or {{}}
                    seen.append([options.get("timeout"), env.get("GIT_TERMINAL_PROMPT")])
                    raise subprocess.TimeoutExpired(args, options.get("timeout") or 0)
                return real(args, *rest, **options)
            agents_clean.subprocess.run = run
            code = sprint_preflight.main(["10"])
            print(json.dumps(seen))
            sys.exit(code)
        ''')
        result = subprocess.run([sys.executable, "-c", driver], env=self.env(), cwd=self.checkout,
                                capture_output=True, text=True, timeout=60, check=False)

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        seen = json.loads(result.stdout.splitlines()[-1])
        self.assertTrue(seen, result.stdout)
        for timeout, prompt in seen:
            self.assertIsNotNone(timeout)
            self.assertEqual(prompt, "0")
        self.assertIn("Warning: the ticket heads on origin could not be listed", result.stderr)
        self.assertIn("timed out", result.stderr)
        self.assertNotIn("Error:", result.stderr)
        self.assertEqual(self.pr_list_calls(), [])

    def test_the_heads_check_makes_a_bounded_number_of_gh_calls(self):
        self.given_earlier_sprint()
        names = [f"feat/ticket-7.{n}-thing" for n in range(1, 16)]
        tip = self.origin_with(*names)
        self.serve({name: self.pull(700 + n, tip, self.EARLIER)
                    for n, name in enumerate(names, 1)})
        self.log.write_text("")

        result = self.preflight("10")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(self.DELETE_70, result.stderr)
        self.assertLessEqual(len(self.pr_list_calls()), 10)
        sprint_lists = [call for call in self.calls() if any("labels=sprint" in a for a in call)]
        self.assertLessEqual(len(sprint_lists), 1)
        self.assertIn("python3 scripts/agents_clean.py --remote`", result.stderr)

    # --- errors and usage ----------------------------------------------------------------

    def test_a_failed_gh_call_is_named(self):
        self.given(fail=(2,))
        self.assertFails(self.preflight("10"), "#2", "502")

    def test_a_missing_sprint_issue_fails(self):
        self.given()
        self.assertFails(self.preflight("99"), "#99")

    def test_usage_errors(self):
        self.given()
        self.assertEqual(self.preflight("--help").returncode, 0)
        for args in ((), ("x",), ("0",), ("10", "11")):
            with self.subTest(args=args):
                self.assertEqual(self.preflight(*args).returncode, 2)

    # --- ownership overlap (template ADR 0064) -------------------------------------------

    def test_disjoint_owns_in_one_wave_pass(self):
        self.given(tickets=[issue(1, ticket_body(1, owns="scripts/a.py")),
                            issue(2, ticket_body(2, owns="scripts/b.py"))])
        self.assertEqual(self.preflight("10").returncode, 0)

    def test_the_same_file_in_one_wave_fails(self):
        self.given(tickets=[issue(1, ticket_body(1, owns="scripts/same.py")),
                            issue(2, ticket_body(2, owns="scripts/same.py"))])
        self.assertFails(self.preflight("10"), "#1", "#2", "scripts/same.py", "same wave")

    def test_a_directory_containing_another_ticket_file_fails(self):
        self.given(tickets=[issue(1, ticket_body(1, owns="scripts/pkg/")),
                            issue(2, ticket_body(2, owns="scripts/pkg/child.py"))])
        self.assertFails(self.preflight("10"), "#1", "#2", "same wave")

    def test_a_glob_matching_a_sibling_path_fails(self):
        self.given(tickets=[issue(1, ticket_body(1, owns="scripts/**/*.py")),
                            issue(2, ticket_body(2, owns="scripts/one.py"))])
        self.assertFails(self.preflight("10"), "#1", "#2", "same wave")

    def test_scoped_overlap_warns_but_passes(self):
        self.given(tickets=[issue(1, ticket_body(1, owns="`scripts/shared.py` (section-a)")),
                            issue(2, ticket_body(2, owns="`scripts/shared.py` (section-b)"))])
        result = self.preflight("10")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Warning:", result.stderr)
        self.assertIn("scopes", result.stderr)

    def test_two_tickets_claiming_a_shared_path_fail(self):
        path = ".agents/config.json"
        self.given(tickets=[issue(1, ticket_body(1, owns=path)),
                            issue(2, ticket_body(2, owns=path))])
        self.assertFails(self.preflight("10"), path, "same wave")

    def test_two_tickets_claiming_changelog_fail(self):
        path = "CHANGELOG.md"
        self.given(tickets=[issue(1, ticket_body(1, owns=path)),
                            issue(2, ticket_body(2, owns=path))])
        self.assertFails(self.preflight("10"), "CHANGELOG.md", "same wave")

    def test_a_missing_owns_line_fails(self):
        body = ticket_body(1).replace("## Plan note", "## Notes")
        self.given(tickets=[issue(1, body)])
        self.assertFails(self.preflight("10"), "#1", "**Owns**:")

    def test_a_generated_mirror_on_owns_fails(self):
        self.given(tickets=[issue(1, ticket_body(1, owns=".claude/skills/foo.md"))])
        self.assertFails(self.preflight("10"), "#1", "generated mirror")

    def test_the_same_path_in_different_waves_passes(self):
        table = tickets_table([(1, 1), (1, 2)])
        tickets = [issue(1, ticket_body(1, owns="scripts/x.py")),
                   issue(2, ticket_body(2, owns="scripts/x.py"))]
        self.given(sprint=issue(10, sprint_body(table), labels=("sprint",)), tickets=tickets)
        self.assertEqual(self.preflight("10").returncode, 0)

    # --- files owned across waves (#989) -------------------------------------------------

    def across_waves(self, owns=("scripts/i18n.json", "scripts/i18n.json"), labels=()):
        """Sprint #10 with ticket #1 in wave 1 and ticket #2 in wave 2, owning `owns`."""
        table = tickets_table([(1, 1), (1, 2)])
        tickets = [issue(1, ticket_body(1, owns=f"`scripts/ticket-1.py`, `{owns[0]}`"),
                         labels=labels),
                   issue(2, ticket_body(2, owns=f"`scripts/ticket-2.py`, `{owns[1]}`"))]
        self.given(sprint=issue(10, sprint_body(table), labels=("sprint",)), tickets=tickets)
        return self.preflight("10")

    def hotspot_warnings(self, result):
        return [line for line in result.stderr.splitlines()
                if line.startswith("Warning:") and "waves" in line]

    def test_a_path_owned_in_two_waves_warns_naming_it_and_both_waves(self):
        """AC1: the warning names the path and each wave, with the ticket in it."""
        warned = self.hotspot_warnings(self.across_waves())
        self.assertEqual(len(warned), 1, warned)
        for text in ("`scripts/i18n.json`", "wave 1 (#1)", "wave 2 (#2)",
                     "`agile-workflow` Section 2, Hotspot files"):
            self.assertIn(text, warned[0])

    def test_paths_owned_in_one_wave_only_do_not_warn(self):
        result = self.across_waves(owns=("scripts/a.json", "scripts/b.json"))
        self.assertEqual(self.hotspot_warnings(result), [], result.stderr)

    def test_the_warning_leaves_the_exit_code_unchanged(self):
        """AC2: the exit code is the one the sprint has without the shared path."""
        for labels, code in (((), 0), (("proposed",), 1)):
            with self.subTest(labels=labels):
                without = self.across_waves(owns=("scripts/a.json", "scripts/b.json"),
                                            labels=labels)
                shared = self.across_waves(labels=labels)
                self.assertEqual(without.returncode, code, without.stderr)
                self.assertEqual(shared.returncode, code, shared.stderr)
                self.assertTrue(self.hotspot_warnings(shared), shared.stderr)

    def test_a_directory_or_glob_holding_another_waves_file_warns(self):
        """#1580 AC6: containment counts as an overlap (template ADR 0064, `items_overlap`)."""
        for owns in (("data/", "data/i18n.json"), ("data/i18n.json", "data/*.json")):
            with self.subTest(owns=owns):
                result = self.across_waves(owns=owns)
                warned = self.hotspot_warnings(result)
                self.assertEqual(len(warned), 1, result.stderr)
                for text in (f"`{owns[0]}`", f"`{owns[1]}`", "wave 1 (#1)", "wave 2 (#2)",
                             "Hotspot files"):
                    self.assertIn(text, warned[0])
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_a_shared_path_owned_across_waves_does_not_warn(self):
        """#1580 AC6: `shared_paths` entries are left out of the hotspot warning."""
        default = self.across_waves(owns=(".agents/config.json", ".agents/config.json"))
        self.assertEqual(self.hotspot_warnings(default), [], default.stderr)
        self.configure(shared_paths=["scripts/i18n.json"])
        configured = self.across_waves()
        self.assertEqual(self.hotspot_warnings(configured), [], configured.stderr)

    # --- the Owns trace of each ticket (#1580) -------------------------------------------

    def commit_files(self, files):
        """Commit `files` (path: text) to the checkout the preflight runs in."""
        for path, text in files.items():
            target = self.checkout / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text)
            self.git("add", path)
        self.git("commit", "-q", "-m", "files")

    def traced(self, plan="", labels=(), criteria=None):
        """Sprint #10 with one ticket, #1, owning `scripts/tool.py`, with `plan` added to its
        `## Plan note`; the checkout holds an importer, a test, a value and a document."""
        if not (self.checkout / "scripts" / "tool.py").exists():
            self.commit_files({"scripts/tool.py": "LIMIT = 3\n",
                               "scripts/user.py": "import tool\n",
                               "tests/test_cli.py": "SCRIPT = 'scripts/tool.py'\n",
                               "docs/limits.md": "The tool stops at LIMIT = 3.\n",
                               "docs/guide.md": "Run `scripts/tool.py`.\n"})
        sections = SECTIONS if criteria is None else SECTIONS.replace(
            "- **AC1** Given x, when y, then z.", criteria)
        body = ticket_body(1, sections=sections, owns="scripts/tool.py") + plan
        table = tickets_table([(1, 1)])
        self.given(sprint=issue(10, sprint_body(table), labels=("sprint",)),
                   tickets=[issue(1, body, labels=labels)])
        return self.preflight("10")

    def trace_warnings(self, result):
        return [line for line in result.stderr.splitlines()
                if line.startswith("Warning: #1:") and "**Trace**:" in line]

    def test_each_tickets_class_1_to_3_candidates_are_printed(self):
        """AC3: classes 1 to 3 on standard output; class 4 is not printed."""
        result = self.traced("- **Values**: `LIMIT = 3`\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        for text in ("#1", "class 1 scripts/user.py: imports scripts/tool.py",
                     "class 2 tests/test_cli.py: names scripts/tool.py",
                     "class 3 docs/limits.md: holds `LIMIT = 3` at line 1"):
            self.assertIn(text, result.stdout)
        self.assertNotIn("docs/guide.md", result.stdout + result.stderr)

    def test_a_candidate_neither_owned_nor_traced_warns(self):
        """AC3: one warning per candidate, naming it and the `**Trace**:` line."""
        result = self.traced("- **Values**: `LIMIT = 3`\n")
        warned = self.trace_warnings(result)
        self.assertEqual(len(warned), 3, result.stderr)
        for path, warning in zip(("scripts/user.py", "tests/test_cli.py", "docs/limits.md"),
                                 warned):
            self.assertIn(path, warning)
            self.assertIn("`agile-workflow` Section 2, Ticket ownership", warning)

    def test_a_trace_line_with_its_reason_disposes_of_a_candidate(self):
        """AC3: a path, directory or glob on a `**Trace**:` line with a reason; none without."""
        plan = ("- **Trace**: `scripts/user.py`: reads only LIMIT\n"
                "- **Trace**: `tests/`, `docs/*.md`\n")
        result = self.traced(plan + "- **Values**: `LIMIT = 3`\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        warned = self.trace_warnings(result)
        self.assertEqual(len(warned), 2, result.stderr)
        self.assertNotIn("scripts/user.py", "\n".join(warned))
        self.assertIn("without its reason", "\n".join(warned))
        self.assertIn("class 1 scripts/user.py: imports scripts/tool.py (Trace: reads only "
                      "LIMIT)", result.stdout)

    def test_the_trace_leaves_the_exit_status_unchanged(self):
        """AC3: the same exit status with and without candidates."""
        for labels, code in (((), 0), (("proposed",), 1)):
            with self.subTest(labels=labels):
                self.setUp()
                result = self.traced(labels=labels)
                self.assertTrue(self.trace_warnings(result), result.stderr)
                self.assertEqual(result.returncode, code, result.stderr)

    def test_an_every_caller_criterion_without_a_values_line_warns(self):
        """AC4: "every caller", "every copy" or "every reader" asks for a `**Values**:` line."""
        for words in ("every caller", "Every copy", "every reader"):
            with self.subTest(words=words):
                self.setUp()
                criteria = f"- **AC1** Given x, when y, then {words} of it changes."
                result = self.traced(criteria=criteria)
                self.assertEqual(result.returncode, 0, result.stderr)
                warned = [line for line in result.stderr.splitlines()
                          if "**Values**:" in line and line.startswith("Warning: #1:")]
                self.assertEqual(len(warned), 1, result.stderr)
                self.assertIn(words.lower(), warned[0].lower())
                listed = self.traced(plan="- **Values**: `LIMIT`\n", criteria=criteria)
                self.assertNotIn("**Values**:", listed.stderr)


if __name__ == "__main__":
    unittest.main()
