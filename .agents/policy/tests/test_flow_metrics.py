"""Tests for scripts/flow_metrics.py, which reports where a sprint's tickets wait (#957).

The report reads GitHub state only: the sprint issue's ticket sub-issues, each ticket's pull
request (from its `**Ticket branch**:` line), the branch's push activity, and the PR timeline
(ready, verdict comments and PR reviews, force pushes, merge). A fake `gh` on PATH serves a synthetic
repository from a state file and logs every call, so the tests also prove the script only reads
and bounds its calls. Each test runs a copy of the script and the helpers it imports next to its
own `.agents/config.json`.

Run: python3 -m unittest discover -s .agents/policy/tests -p 'test_flow_metrics.py' -v
"""
import contextlib
import csv
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

from python_fake import write_python_fake
from script_harness import run_script as run_in_process

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "scripts" / "flow_metrics.py"
REPO = "acme/app"

FAKE_GH = textwrap.dedent('''\
    import json, os, sys
    from urllib.parse import parse_qs, unquote, urlsplit
    args = sys.argv[1:]
    state = json.load(open(os.environ["FAKE_GH_STATE"]))
    with open(os.environ["FAKE_GH_LOG"], "a") as f:
        f.write(json.dumps(args) + "\\n")

    def fail(text):
        sys.stderr.write(text + "\\n")
        sys.exit(1)

    if args[:2] == ["repo", "view"]:
        print(state["repo"])
        sys.exit(0)
    if args[0] != "api":
        fail("fake gh: unexpected call " + " ".join(args))
    if any(a in ("-X", "--method", "-f", "-F", "--field", "--raw-field", "--input")
           for a in args):
        fail("fake gh: a write was attempted")
    endpoint = next(a for a in args[1:] if a.startswith("repos/"))
    for needle in state.get("fail", []):
        if needle in endpoint:
            fail("HTTP 502: Bad Gateway")
    split = urlsplit(endpoint)
    query = {k: v[0] for k, v in parse_qs(split.query).items()}
    parts = split.path.split("/")
    if "/".join(parts[1:3]) != state["repo"]:
        fail("fake gh: wrong repository " + endpoint)
    rest = parts[3:]

    def answer(items):
        if "--paginate" in args:
            if "--slurp" not in args:
                fail("fake gh: --paginate without --slurp")
            pages = [items[i:i + 2] for i in range(0, len(items), 2)] or [[]]
            print(json.dumps(pages))
        else:
            print(json.dumps(items))
        sys.exit(0)

    issues = state["issues"]
    if rest[0] == "issues" and len(rest) == 2 and rest[1].isdigit():
        if rest[1] not in issues:
            fail("HTTP 404: Not Found")
        print(json.dumps(issues[rest[1]]))
        sys.exit(0)
    if rest[0] == "issues" and len(rest) == 3 and rest[2] == "sub_issues":
        answer([issues[str(n)] for n in state["links"].get(rest[1], [])])
    if rest[0] == "issues" and len(rest) == 3 and rest[2] == "timeline":
        answer(state["timelines"].get(rest[1], []))
    if rest == ["issues"]:
        found = [i for i in issues.values()
                 if str((i.get("milestone") or {}).get("number")) == query.get("milestone")]
        if "labels" in query:
            found = [i for i in found
                     if query["labels"] in [l["name"] for l in i.get("labels", [])]]
        answer(found)
    if rest == ["milestones"]:
        answer(state["milestones"])
    if rest == ["pulls"]:
        owner, _, branch = query["head"].partition(":")
        if owner != state["repo"].split("/")[0]:
            fail("fake gh: head without the owner")
        answer([p for p in state["pulls"] if p["head"]["ref"] == branch])
    if rest == ["activity"]:
        answer(state["activity"].get(unquote(query["ref"]), []))
    fail("fake gh: unexpected endpoint " + endpoint)
''')


def ticket(number, branch, title=None, milestone=None):
    first = f"**Ticket branch**: `{branch}`" if branch else "## Context"
    return {"number": number, "title": title or f"feat(scripts): ticket {number}",
            "state": "closed", "body": f"{first}\n\n## Context\nSome work.\n",
            "labels": [], "milestone": milestone}


def sprint(number, title, milestone=None):
    return {"number": number, "title": title, "state": "open",
            "body": "**Sprint branch**: `feat/sprint-9-demo`\n**Goal**: ship it\n",
            "labels": [{"name": "sprint"}], "milestone": milestone}


def pull(number, branch, closes, created, merged=None, draft=False, state="closed",
         keyword="Closes"):
    return {"number": number, "state": state, "draft": draft, "created_at": created,
            "merged_at": merged, "base": {"ref": "feat/sprint-9-demo"},
            "head": {"ref": branch}, "body": f"## Context\n{keyword} #{closes}\n"}


def verdict(at, word, head="0123456789abcdef0123456789abcdef01234567"):
    return {"event": "commented", "created_at": at,
            "body": f"Review.\n\nREVIEW-VERDICT: {word}\nREVIEWED-HEAD: {head}\n"}


def review(at, word, head="0123456789abcdef0123456789abcdef01234567", created=None):
    """A PR-review timeline event. `at` is `submitted_at`; `created` is not the verdict time."""
    item = {"event": "reviewed", "submitted_at": at,
            "body": f"Review.\n\nREVIEW-VERDICT: {word}\nREVIEWED-HEAD: {head}\n"}
    if created is not None:
        item["created_at"] = created
    return item


def event(name, at):
    return {"event": name, "created_at": at}


def t(hour, day=1):
    return f"2026-01-{day:02d}T{hour:02d}:00:00Z"


def demo_state():
    """Sprint #100 with four tickets and Sprint #110 with one, both in milestone M9."""
    m9 = {"number": 5, "title": "M9"}
    issues = [
        sprint(100, "Sprint 9: demo", m9), sprint(110, "Sprint 10: more", m9),
        ticket(101, "feat/ticket-9.1-alpha"), ticket(102, "fix/ticket-9.2-beta"),
        ticket(103, "feat/ticket-9.3-gamma"), ticket(104, "feat/ticket-9.4-delta"),
        ticket(105, None), ticket(111, "feat/ticket-10.1-epsilon"),
        # An issue in the milestone without the sprint label is not a sprint.
        {**ticket(120, "feat/ticket-10.2-zeta"), "milestone": m9},
    ]
    pulls = [
        pull(201, "feat/ticket-9.1-alpha", 101, t(1), merged=t(5)),
        # An older PR of the same branch that was closed unmerged and names no ticket.
        pull(200, "fix/ticket-9.2-beta", 999, t(9), state="closed"),
        pull(202, "fix/ticket-9.2-beta", 102, t(10), merged=t(16), draft=False,
             keyword="Refs"),
        pull(204, "feat/ticket-9.4-delta", 104, t(2), state="open"),
        pull(211, "feat/ticket-10.1-epsilon", 111, t(1, day=2), merged=t(3, day=2)),
    ]
    timelines = {
        "201": [event("labeled", t(1)), verdict(t(2), "CHANGES"),
                {"event": "commented", "created_at": t(2),
                 "body": "REVIEW-VERDICT: APPROVE\n(no head line, so no verdict)\n"},
                event("head_ref_force_pushed", t(3)), verdict(t(4), "APPROVE"),
                event("merged", t(5))],
        "202": [event("ready_for_review", t(11)), verdict(t(13), "APPROVE"),
                event("merged", t(16))],
        "204": [verdict(t(3), "APPROVE")],
        "211": [verdict(t(2, day=2), "APPROVE"), event("merged", t(3, day=2))],
    }
    activity = {
        "refs/heads/feat/ticket-9.1-alpha": [
            {"activity_type": "push", "timestamp": t(1)},
            {"activity_type": "branch_creation", "timestamp": t(0)}],
        "refs/heads/feat/ticket-9.4-delta": [
            {"activity_type": "branch_creation", "timestamp": t(1)}],
        "refs/heads/feat/ticket-10.1-epsilon": [
            {"activity_type": "branch_creation", "timestamp": t(1, day=2)}],
    }
    return {"repo": REPO, "issues": {str(i["number"]): i for i in issues},
            "links": {"100": [101, 102, 103, 104, 105], "110": [111]},
            "pulls": pulls, "timelines": timelines, "activity": activity,
            "milestones": [{"number": 4, "title": "M8"}, m9], "fail": []}


@contextlib.contextmanager
def own_helpers(directory):
    """Hide the modules named like the scripts in `directory` while one of them runs (#1079).

    A `sprint_issues` (or `agent_records`, `lib`) another test imported earlier in the process
    would serve the script's own imports: its CONFIG is the project's `.agents/config.json`, so
    a project's `github_repo` would replace the test's. The entries are hidden for the run, and
    afterwards what the run imported under those names is dropped and the hidden ones return.
    """
    names = {path.stem for path in directory.glob("*.py")}
    names |= {path.name for path in directory.iterdir() if (path / "__init__.py").is_file()}

    def shadowed():
        return [name for name in sys.modules if name.partition(".")[0] in names]

    saved = {name: sys.modules.pop(name) for name in shadowed()}
    saved_path = list(sys.path)
    try:
        yield
    finally:
        for name in shadowed():
            del sys.modules[name]
        sys.modules.update(saved)
        sys.path[:] = saved_path


def load_module():
    spec = importlib.util.spec_from_file_location("flow_metrics_under_test", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    with own_helpers(SCRIPT.parent):
        spec.loader.exec_module(module)
    return module


class FlowMetricsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        scripts = self.tmp / "scripts"
        scripts.mkdir()
        for name in ("flow_metrics.py", "sprint_issues.py", "agent_records.py"):
            shutil.copy(REPO_ROOT / "scripts" / name, scripts / name)
        shutil.copytree(REPO_ROOT / "scripts" / "lib", scripts / "lib")
        (self.tmp / ".agents" / "policy").mkdir(parents=True)
        shutil.copy(REPO_ROOT / ".agents" / "policy" / "session_records.py",
                    self.tmp / ".agents" / "policy" / "session_records.py")
        (self.tmp / ".agents" / "config.json").write_text(json.dumps({"github_repo": REPO}))
        (self.tmp / "bin").mkdir()
        write_python_fake(self.tmp / "bin" / "gh", FAKE_GH)
        self.state_file = self.tmp / "state.json"
        self.log = self.tmp / "gh.log"
        self.log.write_text("")
        self.given(demo_state())

    def given(self, state):
        self.state_file.write_text(json.dumps(state))

    def change(self, **updates):
        state = json.loads(self.state_file.read_text())
        state.update(updates)
        self.given(state)

    def calls(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()]

    def run_script(self, *args, in_process=True):
        env = {**os.environ, "PATH": f"{self.tmp / 'bin'}{os.pathsep}{os.environ['PATH']}",
               "FAKE_GH_STATE": str(self.state_file), "FAKE_GH_LOG": str(self.log)}
        script = self.tmp / "scripts" / "flow_metrics.py"
        if in_process:
            with own_helpers(script.parent):
                return run_in_process(script, args, env=env)
        return subprocess.run([sys.executable, str(script), *args], env=env,
                              capture_output=True, text=True, timeout=60, check=False)

    def rows(self, *args):
        result = self.run_script(*args, "--format", "csv")
        self.assertEqual(result.returncode, 0, result.stderr)
        return list(csv.DictReader(io.StringIO(result.stdout)))

    def ticket_row(self, rows, number):
        return next(r for r in rows if r["ticket"] == f"#{number}")

    # --- per-ticket metrics ----------------------------------------------------------------

    def test_a_merged_ticket_with_a_changes_round_and_a_rebase(self):
        row = self.ticket_row(self.rows("--sprint", "100"), 101)
        self.assertEqual(row["pr"], "#201")
        self.assertEqual(row["state"], "merged")
        self.assertEqual(row["start_source"], "activity")  # branch creation at 00:00
        self.assertEqual(row["cycle_hours"], "5.0")         # 00:00 -> merged 05:00
        self.assertEqual(row["review_wait_hours"], "1.0")   # ready (created) 01:00 -> 02:00
        self.assertEqual(row["merge_wait_hours"], "1.0")    # last APPROVE 04:00 -> 05:00
        self.assertEqual(row["changes_rounds"], "1")        # a verdict needs REVIEWED-HEAD
        self.assertEqual(row["rebases"], "1")

    def test_ready_for_review_and_the_pr_fallback_for_the_start(self):
        row = self.ticket_row(self.rows("--sprint", "100"), 102)
        self.assertEqual(row["pr"], "#202")                 # names the ticket with Refs
        self.assertEqual(row["start_source"], "pr")         # no push activity for the branch
        self.assertEqual(row["cycle_hours"], "6.0")         # PR created 10:00 -> 16:00
        self.assertEqual(row["review_wait_hours"], "2.0")   # ready_for_review 11:00 -> 13:00
        self.assertEqual(row["merge_wait_hours"], "3.0")
        self.assertEqual(row["changes_rounds"], "0")
        self.assertEqual(row["rebases"], "0")

    def test_tickets_without_a_pr_or_a_merge_are_reported(self):
        rows = self.rows("--sprint", "100")
        no_pr = self.ticket_row(rows, 103)
        self.assertEqual((no_pr["pr"], no_pr["state"], no_pr["cycle_hours"]), ("", "no PR", ""))
        open_pr = self.ticket_row(rows, 104)
        self.assertEqual(open_pr["state"], "open")
        self.assertEqual(open_pr["cycle_hours"], "")
        self.assertEqual(open_pr["merge_wait_hours"], "")
        self.assertEqual(open_pr["review_wait_hours"], "1.0")
        no_branch = self.ticket_row(rows, 105)
        self.assertEqual(no_branch["state"], "no ticket branch")

    def test_a_pr_review_verdict_counts_toward_waits_and_changes_rounds(self):
        state = demo_state()
        state["pulls"].append(pull(203, "feat/ticket-9.3-gamma", 103, t(1), merged=t(10)))
        changes = review(t(4), "CHANGES", created=t(2))
        changes["user"] = {"login": "not-a-reviewer"}
        state["timelines"]["203"] = [
            # No submitted_at: a review is timed only by that field, so this is not a verdict.
            {"event": "reviewed", "created_at": t(0),
             "body": "REVIEW-VERDICT: CHANGES\nREVIEWED-HEAD: "
                     "0123456789abcdef0123456789abcdef01234567\n"},
            changes,
            # GitHub's approved state is not a verdict without REVIEWED-HEAD.
            {"event": "reviewed", "submitted_at": t(3), "state": "approved",
             "body": "REVIEW-VERDICT: APPROVE\n"},
            review(t(6), "APPROVE"),
            review(t(12), "APPROVE"),
            event("merged", t(10)),
        ]
        self.given(state)
        row = self.ticket_row(self.rows("--sprint", "100"), 103)
        # Ready is PR creation at 01:00. The review's created_at (02:00) must not win.
        self.assertEqual(row["review_wait_hours"], "3.0")
        self.assertEqual(row["first_verdict"], t(4))
        self.assertEqual(row["merge_wait_hours"], "4.0")   # last APPROVE before the merge
        self.assertEqual(row["last_approve"], t(6))
        self.assertEqual(row["changes_rounds"], "1")       # the author's login is not checked

    def test_merge_wait_uses_the_last_approve_before_the_merge(self):
        state = demo_state()
        state["timelines"]["201"].extend([
            verdict("2026-01-01T04:30:00Z", "APPROVE"),
            verdict(t(8), "APPROVE"),
        ])
        self.given(state)
        row = self.ticket_row(self.rows("--sprint", "100"), 101)
        self.assertEqual(row["last_approve"], "2026-01-01T04:30:00Z")
        self.assertEqual(row["merge_wait_hours"], "0.5")   # 04:30 -> merged 05:00, not 08:00
        self.assertEqual(row["changes_rounds"], "1")

    def test_a_verdict_posted_as_a_comment_and_as_a_review_counts_once(self):
        # #1158 AC2: the same CHANGES on the same head, as a comment and as a PR review.
        state = demo_state()
        state["timelines"]["201"].insert(2, review("2026-01-01T02:01:00Z", "CHANGES"))
        self.given(state)
        row = self.ticket_row(self.rows("--sprint", "100"), 101)
        self.assertEqual(row["changes_rounds"], "1")
        self.assertEqual(row["first_verdict"], t(2))

    def test_a_changes_comment_and_review_with_other_bodies_are_two_rounds(self):
        # #1484 review round 1: only the same post counts once, as in the merge helper.
        state = demo_state()
        other = review("2026-01-01T02:01:00Z", "CHANGES")
        other["body"] = other["body"].replace("Review.", "Other findings.")
        state["timelines"]["201"].insert(2, other)
        self.given(state)
        row = self.ticket_row(self.rows("--sprint", "100"), 101)
        self.assertEqual(row["changes_rounds"], "2")

    def test_two_changes_comments_on_one_head_are_two_rounds(self):
        # A re-review of the same head is a round of its own, as in the merge helper.
        state = demo_state()
        state["timelines"]["201"].insert(2, verdict("2026-01-01T02:30:00Z", "CHANGES"))
        self.given(state)
        row = self.ticket_row(self.rows("--sprint", "100"), 101)
        self.assertEqual(row["changes_rounds"], "2")

    def test_an_unknown_verdict_word_times_the_review_but_neither_approves_nor_counts(self):
        # #1158 AC3: `REVIEW-VERDICT: MAYBE` is a verdict, as in the merge helper: it is the
        # first verdict, but no approval and no CHANGES round.
        state = demo_state()
        state["timelines"]["202"].insert(1, verdict(t(12), "MAYBE"))
        state["timelines"]["202"].insert(3, verdict(t(14), "MAYBE"))
        self.given(state)
        row = self.ticket_row(self.rows("--sprint", "100"), 102)
        self.assertEqual(row["first_verdict"], t(12))
        self.assertEqual(row["review_wait_hours"], "1.0")   # ready 11:00 -> MAYBE 12:00
        self.assertEqual(row["last_approve"], t(13))        # not the MAYBE at 14:00
        self.assertEqual(row["changes_rounds"], "0")

    def test_a_changes_line_without_a_head_is_a_round_but_times_nothing(self):
        # #1158 AC1: the merge helper counts every CHANGES line toward max_review_iterations;
        # without REVIEWED-HEAD it covers no head, so it starts no review wait.
        state = demo_state()
        state["timelines"]["202"].insert(1, {"event": "commented", "created_at": t(12),
                                             "body": "REVIEW-VERDICT: CHANGES\n"})
        self.given(state)
        row = self.ticket_row(self.rows("--sprint", "100"), 102)
        self.assertEqual(row["changes_rounds"], "1")
        self.assertEqual(row["first_verdict"], t(13))

    def test_the_start_is_the_earliest_activity_entry_of_any_type(self):
        state = demo_state()
        state["activity"]["refs/heads/fix/ticket-9.2-beta"] = [
            {"activity_type": "branch_creation", "timestamp": t(9)},
            {"activity_type": "force_push", "timestamp": t(8)},
        ]
        self.given(state)
        row = self.ticket_row(self.rows("--sprint", "100"), 102)
        self.assertEqual(row["start_source"], "activity")
        self.assertEqual(row["start"], t(8))               # not branch_creation at 09:00
        self.assertEqual(row["cycle_hours"], "8.0")        # 08:00 -> merged 16:00

    def test_text_report_shows_each_ticket_and_the_sprint_summary(self):
        result = self.run_script("--sprint", "100", in_process=False)  # a real interpreter
        self.assertEqual(result.returncode, 0, result.stderr)
        out = result.stdout
        self.assertIn("Sprint #100", out)
        self.assertIn("Sprint 9: demo", out)
        for number in (101, 102, 103, 104, 105):
            self.assertIn(f"#{number}", out)
        # Cycle times 5.0 and 6.0: median 5.5, p85 5.85.
        cycle = next(line for line in out.splitlines() if line.strip().startswith("cycle"))
        self.assertIn("5.5", cycle)
        self.assertIn("5.8", cycle)

    def test_sprint_summary_rows_in_csv(self):
        rows = self.rows("--sprint", "100")
        median = next(r for r in rows if r["ticket"] == "median")
        p85 = next(r for r in rows if r["ticket"] == "p85")
        self.assertEqual(median["cycle_hours"], "5.5")
        self.assertEqual(p85["cycle_hours"], "5.8")         # 5.85 rounded to one decimal
        self.assertEqual(median["changes_rounds"], "0.5")

    # --- statistics -----------------------------------------------------------------------

    def test_median_and_p85(self):
        stats = load_module().stats
        self.assertEqual(stats([]), (None, None))
        self.assertEqual(stats([4.0]), (4.0, 4.0))
        self.assertEqual(stats([3.0, 1.0, 2.0]), (2.0, 2.7))
        median, p85 = stats([1.0, 2.0, 3.0, 4.0])
        self.assertEqual(median, 2.5)
        self.assertAlmostEqual(p85, 3.55)

    def test_a_sprint_with_no_tickets(self):
        self.change(links={"100": []})
        result = self.run_script("--sprint", "100")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("no tickets", result.stdout)

    # --- milestone ------------------------------------------------------------------------

    def test_milestone_aggregates_its_sprints(self):
        rows = self.rows("--milestone", "M9")
        self.assertEqual({r["sprint"] for r in rows if r["ticket"].startswith("#")},
                         {"#100", "#110"})
        self.assertNotIn("#120", [r["ticket"] for r in rows])
        overall = next(r for r in rows if r["sprint"] == "milestone" and r["ticket"] == "median")
        self.assertEqual(overall["cycle_hours"], "5.0")     # cycles 5.0, 6.0, 2.0

    def test_unknown_milestone_is_a_usage_error(self):
        result = self.run_script("--milestone", "M77")
        self.assertEqual(result.returncode, 2)
        self.assertIn("M77", result.stderr)

    def test_a_milestone_with_no_sprints_prints_a_zero_summary(self):
        result = self.run_script("--milestone", "M8")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Milestone M8: 0 sprints, 0 tickets, 0 merged", result.stdout)
        self.assertIn("median", result.stdout)
        self.assertIn("p85", result.stdout)

    def test_the_docstring_states_verdict_rebase_and_start_rules(self):
        doc = load_module().__doc__
        self.assertIn("author is not checked", doc)
        self.assertIn("`reviewed`", doc)
        self.assertIn("submitted_at", doc)
        self.assertIn("head_ref_force_pushed", doc)
        self.assertIn("amends a fix round", doc)
        self.assertIn("any type", doc)
        self.assertIn("not only", doc)
        self.assertIn("`branch_creation` or `push`", doc)
        self.assertIn("scripts/lib/verdicts.py", doc)
        self.assertIn("counts once", doc)

    # --- CSV safety -----------------------------------------------------------------------

    def test_csv_cells_cannot_start_a_formula(self):
        state = demo_state()
        state["issues"]["101"]["title"] = "=HYPERLINK(\"x\")"
        state["issues"]["102"]["title"] = "-1+2"
        state["issues"]["104"]["title"] = "@SUM(A1)"
        self.given(state)
        rows = self.rows("--sprint", "100")
        titles = {r["ticket"]: r["title"] for r in rows if r["ticket"].startswith("#")}
        self.assertEqual(titles["#101"], "'=HYPERLINK(\"x\")")
        self.assertEqual(titles["#102"], "'-1+2")
        self.assertEqual(titles["#104"], "'@SUM(A1)")

    # --- failures and read-only -----------------------------------------------------------

    def test_a_failing_gh_call_exits_3_naming_it(self):
        for needle in ("issues/100/sub_issues", "issues/201/timeline", "activity", "pulls"):
            with self.subTest(needle=needle):
                self.change(fail=[needle])
                result = self.run_script("--sprint", "100")
                self.assertEqual(result.returncode, 3, result.stdout)
                self.assertIn(needle, result.stderr)

    def test_it_only_reads_and_bounds_its_calls(self):
        self.assertEqual(self.run_script("--sprint", "100").returncode, 0)
        calls = self.calls()
        self.assertTrue(calls)
        for call in calls:
            self.assertFalse({"-X", "--method", "-f", "-F", "--input"} & set(call), call)
        # Two calls for the sprint, at most three per ticket (5 tickets).
        self.assertLessEqual(len([c for c in calls if c[0] == "api"]), 2 + 3 * 5)

    # --- isolation from the project (#1079) -----------------------------------------------

    def test_a_helper_loaded_earlier_never_serves_the_copy(self):
        # Another test of the same process may have imported the real `sprint_issues`, whose
        # CONFIG is the project's `.agents/config.json`. In a project whose `github_repo` names
        # its own repository, the copy must still ask only the repository its own config names.
        project = self.tmp / "project"
        (project / ".agents").mkdir(parents=True)
        (project / ".agents" / "config.json").write_text(
            json.dumps({"github_repo": "other-owner/other-repo"}))
        spec = importlib.util.spec_from_file_location(
            "sprint_issues", REPO_ROOT / "scripts" / "sprint_issues.py")
        loaded = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(loaded)
        loaded.CONFIG = project / ".agents" / "config.json"
        saved = sys.modules.get("sprint_issues")
        sys.modules["sprint_issues"] = loaded
        if saved is None:
            self.addCleanup(sys.modules.pop, "sprint_issues", None)
        else:
            self.addCleanup(sys.modules.__setitem__, "sprint_issues", saved)
        row = self.ticket_row(self.rows("--sprint", "100"), 101)
        self.assertEqual(row["pr"], "#201")
        endpoints = [a for call in self.calls() for a in call if a.startswith("repos/")]
        self.assertTrue(endpoints)
        for endpoint in endpoints:
            self.assertTrue(endpoint.startswith(f"repos/{REPO}/"), endpoint)


if __name__ == "__main__":
    unittest.main()
