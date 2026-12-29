"""Tests for scripts/sprint_issues.py, which links ticket issues under their sprint issue.

At sprint start the Lead links each ticket as a sub-issue of the sprint issue, checks its
`**Ticket branch**:` line, and gives it the sprint's milestone (`agile-workflow` Section 3). A
fake `gh` on PATH keeps the issues in a state file, so a write made by one run is seen by the
next: that is what the idempotency test relies on. Each test runs a copy of the script next to
its own `.agents/config.json`, so the repository's configuration does not leak in.

Run: python3 -m unittest discover -s .agents/policy/tests -v
"""
import importlib.util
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
from script_harness import run_script as run_in_process

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "scripts" / "sprint_issues.py"
sys.path.insert(0, str(REPO_ROOT / ".agents" / "policy"))
import policy  # noqa: E402

REPO = "acme/app"
PLAN_NOTE = "\n## Plan note\n- **Owns**: `scripts/example.py`\n"
GOOD = ("**Ticket branch**: `feat/ticket-9.5-sprint-issues`\n\n## Context\n" + PLAN_NOTE)


def body_with_owns(body):
    """Append a plan note for ticket bodies that need one (not changelog or release issues)."""
    if not body or "## Plan note" in body:
        return body
    first = body.splitlines()[0]
    if "`docs/sprint-" in first and "changelog" in first:
        return body
    if first.startswith("**Ticket branch**: `chore/release"):
        return body
    return body.rstrip() + PLAN_NOTE
# A sprint with a branch; a patch sprint's body has no such line (`agile-workflow`).
SPRINT = "**Sprint branch**: `feat/sprint-9-upstream`\n**Goal**: ship it\n"
PATCH_SPRINT = "**Goal**: release v0.15.1\n\nPatch sprint (no sprint branch).\n"

FAKE_GH = textwrap.dedent('''\
    import json, os, sys
    args = sys.argv[1:]
    path = os.environ["FAKE_GH_STATE"]
    state = json.load(open(path))
    with open(os.environ["FAKE_GH_LOG"], "a") as f:
        f.write(json.dumps(args) + "\\n")

    def done(payload, code=0):
        json.dump(state, open(path, "w"))
        print(json.dumps(payload))
        sys.exit(code)

    if args[:2] == ["repo", "view"]:
        print(state["repo"])
        sys.exit(0)
    if args[0] != "api":
        sys.exit("fake gh: unexpected call " + " ".join(args))
    method = "GET"
    if "-X" in args:
        method = args[args.index("-X") + 1]
    fields = dict(a.partition("=")[::2] for f, a in zip(args, args[1:]) if f == "-F")
    endpoint = next(a for a in args[1:] if a.startswith("repos/"))
    parts = endpoint.split("/")
    if "/".join(parts[1:3]) != state["repo"]:
        sys.exit("fake gh: wrong repository " + endpoint)
    number = parts[4]
    if number in state.get("fail", []):
        sys.stderr.write("HTTP 502: Bad Gateway\\n")
        sys.exit(1)
    issues = state["issues"]
    if number not in issues:
        sys.stderr.write("HTTP 404: Not Found\\n")
        sys.exit(1)
    def parent(child):
        """The parent number of `child`, from the links; GitHub allows one parent."""
        return next((p for p, kids in state["links"].items() if child in kids), None)

    if endpoint.endswith("/sub_issue") and method == "DELETE":
        children = state["links"].setdefault(number, [])
        child = next(n for n, i in issues.items() if str(i["id"]) == fields["sub_issue_id"])
        if child not in children:
            sys.stderr.write("HTTP 404: Not Found\\n")
            sys.exit(1)
        children.remove(child)
        done(issues[number])
    if endpoint.endswith("/sub_issues"):
        children = state["links"].setdefault(number, [])
        if method == "POST":
            child = next(n for n, i in issues.items() if str(i["id"]) == fields["sub_issue_id"])
            if child in children:
                sys.stderr.write("HTTP 422: sub-issue already exists\\n")
                sys.exit(1)
            old = parent(child)
            if old is not None or issues[child].get("parent_issue_url"):
                if fields.get("replace_parent") != "true":
                    sys.stderr.write("HTTP 422: Validation Failed: the issue already has a "
                                     "parent\\n")
                    sys.exit(1)
                if old is not None:
                    state["links"][old].remove(child)
                issues[child].pop("parent_issue_url", None)
            children.append(child)
            done(issues[number])
        items = [{"number": int(n), "id": issues[n]["id"]} for n in children]
        if "--paginate" in args:
            pages = [items[i:i + 30] for i in range(0, len(items), 30)] or [[]]
            if "--slurp" in args:
                done(pages)
            sys.exit("fake gh: --paginate without --slurp")
        done(items[:30])
    if method == "PATCH":
        issues[number]["milestone"] = {"number": int(fields["milestone"])}
        done(issues[number])
    answer = dict(issues[number])
    if parent(number) is not None:
        answer["parent_issue_url"] = (f"https://api.github.com/repos/{state['repo']}/issues/"
                                      f"{parent(number)}")
    # `gains` makes an issue gain a milestone once it has been read `after` times, as when
    # someone sets one between this script's read and its write (#991). `changes` applies
    # other fields the same way, so a close or a transfer between those reads is visible
    # only on the next read (#1045). The answer above is the issue as this read found it.
    gain = state.get("gains", {}).get(number)
    if gain:
        state.setdefault("reads", {})[number] = state.get("reads", {}).get(number, 0) + 1
        if state["reads"][number] == gain["after"]:
            issues[number]["milestone"] = gain["milestone"]
    change = state.get("changes", {}).get(number)
    if change:
        state.setdefault("reads", {})[number] = state.get("reads", {}).get(number, 0) + 1
        if state["reads"][number] == change["after"]:
            issues[number].update(change["fields"])
    done(answer)
''')


def issue(number, body=GOOD, milestone=None):
    return {"number": number, "id": number * 1000 + 7, "body": body,
            "milestone": {"number": milestone, "title": "M7"} if milestone else None}


def reported(number, milestone=None, title="M05", state="open"):
    """A reported issue a ticket resolves, as the REST API returns it."""
    return {"number": number, "id": number * 1000 + 7, "body": "A bug.\n", "state": state,
            "repository_url": f"https://api.github.com/repos/{REPO}",
            "milestone": {"number": milestone, "title": title} if milestone else None}


class SprintIssuesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        (self.tmp / "scripts").mkdir()
        shutil.copy(SCRIPT, self.tmp / "scripts" / "sprint_issues.py")
        shutil.copy(REPO_ROOT / "scripts" / "agent_merge.py", self.tmp / "scripts" / "agent_merge.py")
        shutil.copytree(REPO_ROOT / "scripts" / "lib", self.tmp / "scripts" / "lib")
        (self.tmp / ".agents").mkdir()
        self.configure({"github_repo": REPO})
        (self.tmp / "bin").mkdir()
        write_python_fake(self.tmp / "bin" / "gh", FAKE_GH)
        self.state_file = self.tmp / "state.json"
        self.log = self.tmp / "gh.log"
        self.log.write_text("")

    # --- helpers -------------------------------------------------------------------------

    def configure(self, config):
        (self.tmp / ".agents" / "config.json").write_text(json.dumps(config))

    def given(self, issues, links=None, fail=(), repo=REPO):
        state = {"repo": repo, "issues": {str(i["number"]): i for i in issues},
                 "links": {str(k): [str(n) for n in v] for k, v in (links or {}).items()},
                 "fail": [str(n) for n in fail]}
        self.state_file.write_text(json.dumps(state))

    def gains_after_first_read(self, number, milestone, title):
        """Issue `number` gains milestone `milestone` right after the script first reads it."""
        state = self.state()
        state["gains"] = {str(number): {"after": 1,
                                        "milestone": {"number": milestone, "title": title}}}
        self.state_file.write_text(json.dumps(state))

    def changes_after_first_read(self, number, **fields):
        """Issue `number` gains `fields` right after the script first reads it."""
        state = self.state()
        state["changes"] = {str(number): {"after": 1, "fields": fields}}
        self.state_file.write_text(json.dumps(state))

    def state(self):
        return json.loads(self.state_file.read_text())

    def calls(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()]

    def writes(self):
        return [c for c in self.calls() if "-X" in c]

    def run_script(self, *args, in_process=True):
        """Run the copy; in process (script_harness) unless `in_process` is False."""
        env = {**os.environ, "PATH": f"{self.tmp / 'bin'}{os.pathsep}{os.environ['PATH']}",
               "FAKE_GH_STATE": str(self.state_file), "FAKE_GH_LOG": str(self.log)}
        if in_process:
            return run_in_process(self.tmp / "scripts" / "sprint_issues.py", args, env=env)
        return subprocess.run([sys.executable, str(self.tmp / "scripts" / "sprint_issues.py"),
                               *args], env=env, capture_output=True, text=True, timeout=60,
                              check=False)

    # --- dry run -------------------------------------------------------------------------

    def test_dry_run_lists_each_action_and_writes_nothing(self):
        self.given([issue(10, milestone=3), issue(11), issue(12)])
        result = self.run_script("10", "11", "12", in_process=False)  # a real interpreter
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.writes(), [])
        self.assertIn("would link #11 under #10", result.stdout)
        self.assertIn("would link #12 under #10", result.stdout)
        self.assertIn("would set milestone 3 on #11", result.stdout)
        self.assertIn("dry run", result.stdout)
        self.assertEqual(self.state()["links"], {"10": []})

    # --- apply ---------------------------------------------------------------------------

    def test_apply_links_and_sets_the_milestone(self):
        self.given([issue(10, milestone=3), issue(11)])
        result = self.run_script("--apply", "10", "11")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(["api", "-X", "POST", f"repos/{REPO}/issues/10/sub_issues",
                       "-F", "sub_issue_id=11007"], self.writes())
        self.assertIn(["api", "-X", "PATCH", f"repos/{REPO}/issues/11",
                       "-F", "milestone=3"], self.writes())
        self.assertEqual(self.state()["links"]["10"], ["11"])
        self.assertEqual(self.state()["issues"]["11"]["milestone"]["number"], 3)
        self.assertIn("linked #11 under #10", result.stdout)
        self.assertIn("set milestone 3 on #11", result.stdout)

    def test_apply_twice_writes_once(self):
        self.given([issue(10, milestone=3), issue(11), issue(12, milestone=3)])
        first = self.run_script("--apply", "10", "11", "12")
        self.assertEqual(first.returncode, 0, first.stderr)
        writes = len(self.writes())
        self.assertEqual(writes, 3)
        second = self.run_script("--apply", "10", "11", "12")
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(len(self.writes()), writes)
        self.assertIn("#11 already linked under #10", second.stdout)
        self.assertEqual(self.state()["links"]["10"], ["11", "12"])

    def test_sub_issues_beyond_the_first_page_count_as_linked(self):
        others = [issue(n, milestone=3) for n in range(100, 131)]
        self.given([issue(10, milestone=3), issue(99, milestone=3), *others],
                   links={10: [n for n in range(100, 131)] + [99]})
        result = self.run_script("--apply", "10", "99")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("#99 already linked under #10", result.stdout)
        self.assertEqual(self.writes(), [])

    def test_a_ticket_with_its_own_milestone_keeps_it(self):
        self.given([issue(10, milestone=3), issue(11, milestone=5)])
        result = self.run_script("--apply", "10", "11")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(any("milestone=3" in c for c in self.writes()))
        self.assertEqual(self.state()["issues"]["11"]["milestone"]["number"], 5)

    def test_a_ticket_that_gains_a_milestone_before_the_write_is_not_changed(self):
        # #991: the ticket is read again right before the write, so a milestone set since the
        # first read is kept; another milestone than the sprint's is warned about, naming both.
        cases = {"another milestone": 5, "the sprint's milestone": 3}
        for name, gained in cases.items():
            with self.subTest(case=name):
                self.log.write_text("")
                self.given([issue(10, milestone=3), issue(11)])
                self.gains_after_first_read(11, gained, "M7")
                result = self.run_script("--apply", "10", "11")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertFalse(any(a.startswith("milestone=") for c in self.writes()
                                     for a in c))
                self.assertEqual(self.state()["issues"]["11"]["milestone"]["number"], gained)
                self.assertNotIn("set milestone", result.stdout)
                warnings = [line for line in result.stderr.splitlines()
                            if line.startswith("Warning:")]
                if gained == 3:
                    self.assertEqual(warnings, [])
                    continue
                self.assertEqual(len(warnings), 1, result.stderr)
                for text in ("#11", "milestone 5", "milestone 3"):
                    self.assertIn(text, warnings[0])

    def test_a_sprint_without_milestone_sets_none(self):
        self.given([issue(10), issue(11)])
        result = self.run_script("--apply", "10", "11")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("sprint #10 has no milestone", result.stdout)
        self.assertFalse(any(a.startswith("milestone=") for c in self.writes() for a in c))

    # --- a ticket under another sprint (#461) --------------------------------------------

    def test_a_ticket_under_another_sprint_is_refused_without_move(self):
        """GitHub allows one parent: a revived ticket is never re-parented silently."""
        self.given([issue(9, milestone=2), issue(10, milestone=3), issue(11, milestone=2)],
                   links={9: [11]})
        for args in (("--apply", "10", "11"), ("10", "11")):
            with self.subTest(args=args):
                result = self.run_script(*args)
                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn("#11", result.stderr)
                self.assertIn("#9", result.stderr)
                self.assertIn("--move", result.stderr)
                self.assertEqual(self.writes(), [])
                self.assertEqual(self.state()["links"], {"9": ["11"], "10": []})

    def test_move_moves_a_ticket_from_another_sprint(self):
        self.given([issue(9, milestone=2), issue(10, milestone=3), issue(11, milestone=2)],
                   links={9: [11]})
        result = self.run_script("--move", "--apply", "10", "11")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.writes(), [["api", "-X", "POST",
                                          f"repos/{REPO}/issues/10/sub_issues",
                                          "-F", "sub_issue_id=11007",
                                          "-F", "replace_parent=true"]])
        self.assertIn("moved #11 from #9 to #10", result.stdout)
        self.assertEqual(self.state()["links"], {"9": [], "10": ["11"]})

    def test_move_warns_when_the_ticket_keeps_another_milestone(self):
        # The moved ticket keeps its milestone; a difference is said, not silent (#494, #512).
        for args in (("--move", "--apply", "10", "11"), ("--move", "10", "11")):
            with self.subTest(args=args):
                self.given([issue(9, milestone=2), issue(10, milestone=3),
                            issue(11, milestone=2)], links={9: [11]})
                result = self.run_script(*args)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("Warning: #11", result.stderr)
                self.assertIn("milestone 2", result.stderr)
                self.assertIn("milestone 3", result.stderr)
                self.assertFalse(any(a.startswith("milestone=") for c in self.writes()
                                     for a in c))
                self.assertEqual(self.state()["issues"]["11"]["milestone"]["number"], 2)

    def test_move_says_nothing_when_the_milestones_match(self):
        self.given([issue(9, milestone=3), issue(10, milestone=3), issue(11, milestone=3)],
                   links={9: [11]})
        result = self.run_script("--move", "--apply", "10", "11")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("Warning", result.stderr)

    def test_move_dry_run_reports_the_move_and_writes_nothing(self):
        self.given([issue(9, milestone=2), issue(10, milestone=3), issue(11, milestone=2)],
                   links={9: [11]})
        result = self.run_script("--move", "10", "11")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("would move #11 from #9 to #10", result.stdout)
        self.assertEqual(self.writes(), [])
        self.assertEqual(self.state()["links"], {"9": ["11"], "10": []})

    def test_move_names_a_parent_in_another_repository_in_full(self):
        other = issue(11, milestone=2)
        other["parent_issue_url"] = "https://api.github.com/repos/acme/other/issues/4"
        self.given([issue(10, milestone=3), other])
        refused = self.run_script("--apply", "10", "11")
        self.assertEqual(refused.returncode, 1, refused.stdout)
        self.assertIn("acme/other#4", refused.stderr)
        self.assertEqual(self.writes(), [])
        moved = self.run_script("--move", "--apply", "10", "11")
        self.assertEqual(moved.returncode, 0, moved.stderr)
        self.assertIn("moved #11 from acme/other#4 to #10", moved.stdout)

    def test_move_leaves_a_ticket_already_under_this_sprint_alone(self):
        self.given([issue(10, milestone=3), issue(11, milestone=3)], links={10: [11]})
        result = self.run_script("--move", "--apply", "10", "11")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("#11 already linked under #10", result.stdout)
        self.assertEqual(self.writes(), [])

    def test_move_links_a_ticket_without_a_parent_as_before(self):
        self.given([issue(10, milestone=3), issue(11, milestone=3)])
        result = self.run_script("--move", "--apply", "10", "11")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.writes(), [["api", "-X", "POST",
                                          f"repos/{REPO}/issues/10/sub_issues",
                                          "-F", "sub_issue_id=11007"]])
        self.assertIn("linked #11 under #10", result.stdout)

    # --- --unlink: a ticket taken out of a sprint (#1336) ---------------------------------

    UNLINK = ["api", "-X", "DELETE", f"repos/{REPO}/issues/10/sub_issue",
              "-F", "sub_issue_id=11007"]

    def test_unlink_dry_run_prints_the_action_and_writes_nothing(self):
        self.given([issue(10, milestone=3), issue(11, milestone=3)], links={10: [11]})
        result = self.run_script("--unlink", "10", "11", in_process=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("would unlink #11 from #10", result.stdout)
        self.assertIn("dry run", result.stdout)
        self.assertEqual(self.writes(), [])
        self.assertEqual(self.state()["links"], {"10": ["11"]})

    def test_unlink_apply_removes_the_link_and_keeps_the_milestone(self):
        for kept in (3, 5, None):
            with self.subTest(milestone=kept):
                self.log.write_text("")
                self.given([issue(10, milestone=3), issue(11, milestone=kept)],
                           links={10: [11]})
                result = self.run_script("--apply", "--unlink", "10", "11")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(self.writes(), [self.UNLINK])
                self.assertIn("unlinked #11 from #10", result.stdout)
                self.assertEqual(self.state()["links"], {"10": []})
                self.assertEqual(self.state()["issues"]["11"]["milestone"],
                                 issue(11, milestone=kept)["milestone"])

    def test_unlink_apply_twice_writes_once(self):
        self.given([issue(10, milestone=3), issue(11, milestone=3), issue(12, milestone=3)],
                   links={10: [11, 12]})
        first = self.run_script("--apply", "--unlink", "10", "11")
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual(len(self.writes()), 1)
        second = self.run_script("--apply", "--unlink", "10", "11")
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(len(self.writes()), 1)
        self.assertIn("#11 is not linked under #10", second.stdout)
        self.assertEqual(self.state()["links"], {"10": ["12"]})

    def test_unlink_leaves_a_ticket_under_another_issue_alone(self):
        self.given([issue(9, milestone=2), issue(10, milestone=3), issue(11, milestone=2)],
                   links={9: [11]})
        result = self.run_script("--apply", "--unlink", "10", "11")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("#11 is not linked under #10", result.stdout)
        self.assertIn("#9", result.stdout)
        self.assertEqual(self.writes(), [])
        self.assertEqual(self.state()["links"], {"9": ["11"], "10": []})

    def test_unlink_needs_no_branch_line(self):
        """A ticket taken out of a sprint is unlinked whatever its body holds."""
        self.given([issue(10, milestone=3), issue(11, body="No branch line.\n", milestone=3)],
                   links={10: [11]})
        result = self.run_script("--apply", "--unlink", "10", "11")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.writes(), [self.UNLINK])

    def test_unlink_with_move_is_a_usage_error(self):
        self.given([issue(10, milestone=3), issue(11, milestone=3)], links={10: [11]})
        result = self.run_script("--unlink", "--move", "10", "11")
        self.assertEqual(result.returncode, 2)
        self.assertEqual(self.calls(), [])

    # --- the branch line -----------------------------------------------------------------

    def test_a_missing_branch_line_exits_1_and_names_the_ticket(self):
        self.given([issue(10, milestone=3), issue(11), issue(12, body="no line\n" + GOOD)])
        result = self.run_script("--apply", "10", "11", "12")
        self.assertEqual(result.returncode, 1)
        self.assertIn("#12", result.stderr)
        self.assertIn("Ticket branch", result.stderr)
        self.assertNotIn("#11", result.stderr)
        # Reported, never written: no write touches a body, and the other actions still ran.
        self.assertFalse(any(a.startswith("body=") for c in self.writes() for a in c))
        self.assertEqual(self.state()["links"]["10"], ["11", "12"])

    def test_branch_lines_that_do_not_name_a_ticket_branch_fail(self):
        bad = ["**Ticket branch**: `oops`",
               "**Ticket branch**: feat/ticket-9.5-x",
               "**Ticket branch**: `feat/ticket-9.5-`",
               "**Ticket branch**: `feat/ticket-36.1bc-x`",
               "**Ticket branch**: `feat/ticket-36.1B-x`",
               "**Ticket branch**: `feat/split-36.1b-x`",
               "**Sprint branch**: `feat/sprint-9-upstream`",
               "**Ticket branch**: `docs/sprint-9-changelog-x`",
               "**Ticket branch**: `docs/sprint-changelog`",
               "**Ticket branch**: `chore/release-3.7`",
               "**Ticket branch**: `feat/release-3.7.0`",
               "**Ticket branch**: `fix/release-tests`",
               "", None]
        for body in bad:
            with self.subTest(body=body):
                self.log.write_text("")
                self.given([issue(10, body=SPRINT, milestone=3),
                            issue(11, body=body, milestone=3)],
                           links={10: [11]})
                result = self.run_script("10", "11")
                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn("#11", result.stderr)

    def test_branch_lines_that_name_a_ticket_branch_pass(self):
        good = ["**Ticket branch**: `fix/ticket-2b.1-retry`\r\nmore",
                # A ticket split by the size cap continues its number: 36.1, 36.1b (#487).
                "**Ticket branch**: `feat/ticket-36.1b-x`",
                "**Ticket branch**: `feat/ticket-36.1-x`",
                "**Ticket branch**: `ci/ticket-2b.3c-x`",
                "**Ticket branch**: `docs/ticket-10.12-a_b.c`  \n",
                "**Ticket branch**: `docs/sprint-9-changelog`\n\n## Scope",
                "**Ticket branch**: `docs/sprint-2b-changelog`",
                "**Ticket branch**: `chore/release-3.7.0`",
                "**Ticket branch**: `chore/release-v3.8.0`"]
        for body in good:
            with self.subTest(body=body):
                self.given([issue(10, milestone=3), issue(11, body=body_with_owns(body),
                                                      milestone=3)], links={10: [11]})
                result = self.run_script("10", "11")
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_a_patch_sprint_accepts_type_slug_ticket_branches(self):
        """A patch sprint has no sprint branch: its tickets use `<type>/<slug>` (#266)."""
        good = ["**Ticket branch**: `fix/release-tests`",
                "**Ticket branch**: `docs/renumber-0x`\n\n## Scope",
                "**Ticket branch**: `fix/ticket-2b.1-retry`",
                "**Ticket branch**: `chore/release-0.15.1`"]
        for body in good:
            with self.subTest(body=body):
                self.given([issue(10, body=PATCH_SPRINT, milestone=3),
                            issue(11, body=body_with_owns(body), milestone=3)], links={10: [11]})
                result = self.run_script("10", "11")
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_a_patch_sprint_still_rejects_malformed_branches(self):
        bad = ["**Ticket branch**: `oops`",
               "**Ticket branch**: `fix/`",
               "**Ticket branch**: `fixes/x`",
               "**Ticket branch**: `fix/Release Tests`",
               "**Ticket branch**: `feat/ticket-9.5-`",
               "**Ticket branch**: `feat/sprint-9-upstream`",
               "**Ticket branch**: `docs/sprint-9-changelog-x`",
               "**Ticket branch**: `chore/release-3.7`",
               "**Ticket branch**: `dev`",
               "", None]
        for body in bad:
            with self.subTest(body=body):
                self.given([issue(10, body=PATCH_SPRINT, milestone=3),
                            issue(11, body=body, milestone=3)], links={10: [11]})
                result = self.run_script("10", "11")
                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn("<type>/<slug>", result.stderr)

    def test_a_sprint_with_a_branch_names_only_the_ticket_form(self):
        self.given([issue(10, body=SPRINT, milestone=3),
                    issue(11, body="**Ticket branch**: `fix/release-tests`", milestone=3)],
                   links={10: [11]})
        result = self.run_script("10", "11")
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertNotIn("<type>/<slug>", result.stderr)

    # --- the reported issue line (#754) --------------------------------------------------

    BRANCH = "**Ticket branch**: `fix/ticket-9.5-split`\n"

    def test_a_well_formed_resolves_line_passes(self):
        for line in ("**Resolves**: #747", "**Resolves**: #747, #748",
                     "**Resolves**: #747,#748  \r", ""):
            with self.subTest(line=line):
                self.given([issue(10, body=SPRINT, milestone=3),
                            issue(11, body=body_with_owns(f"{self.BRANCH}{line}\n\n## Context\n"),
                                  milestone=3),
                            reported(747, milestone=3), reported(748, milestone=3)],
                           links={10: [11]})
                result = self.run_script("10", "11")
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_a_malformed_resolves_line_exits_1_and_names_the_ticket(self):
        for line in ("**Resolves**: 747", "**Resolves**: #747 and #748", "**Resolves**:",
                     "**Resolves**: acme/app#747", "**Resolves**: #747,", "**Resolves**: #0"):
            with self.subTest(line=line):
                self.given([issue(10, body=SPRINT, milestone=3), issue(11, milestone=3),
                            issue(12, body=f"{self.BRANCH}{line}\n", milestone=3)],
                           links={10: [11, 12]})
                result = self.run_script("10", "11", "12")
                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn("#12", result.stderr)
                self.assertIn("**Resolves**: #<n>", result.stderr)
                self.assertNotIn("#11", result.stderr)

    def test_a_resolves_line_inside_a_code_fence_is_ignored(self):
        """A quoted template example is not the ticket's own line (#794)."""
        for fence in ("```", "~~~", "````"):
            with self.subTest(fence=fence):
                example = f"{fence}markdown\n**Resolves**: #<n>[, #<m>]\n{fence}\n"
                self.given([issue(10, body=SPRINT, milestone=3),
                            issue(11, body=body_with_owns(f"{self.BRANCH}\n## Context\n"
                                                          f"{example}"),
                                  milestone=3)], links={10: [11]})
                result = self.run_script("10", "11")
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_a_malformed_resolves_line_outside_a_fence_still_fails(self):
        body = (f"{self.BRANCH}**Resolves**: 747\n\n## Context\n"
                "```\n**Resolves**: #747\n```\n")
        self.given([issue(10, body=SPRINT, milestone=3), issue(11, body=body, milestone=3)],
                   links={10: [11]})
        result = self.run_script("10", "11")
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("#11", result.stderr)
        self.assertIn("**Resolves**: #<n>", result.stderr)

    def test_the_resolves_form_matches_the_project_sync_component(self):
        # Installed projects carry the component under .github/scripts/; the template under
        # components/. The sync reads the line this script checks.
        copies = [REPO_ROOT / ".github" / "scripts" / "project_sync.py",
                  REPO_ROOT / "components" / "project-sync" / "project_sync.py"]
        found = [path for path in copies if path.is_file()]
        if not found:
            self.skipTest("the Project Sync component is not installed")

        def load(path, name):
            spec = importlib.util.spec_from_file_location(name, path)
            module = importlib.util.module_from_spec(spec)
            sys.modules[name] = module  # dataclasses look their module up there
            self.addCleanup(sys.modules.pop, name, None)
            spec.loader.exec_module(module)
            return module

        sys.path.insert(0, str(SCRIPT.parent))  # sprint_issues imports lib.branches
        self.addCleanup(sys.path.remove, str(SCRIPT.parent))
        script = load(SCRIPT, "sprint_issues_copy")
        for path in found:
            copy = load(path, "project_sync_copy")
            with self.subTest(copy=str(path.relative_to(REPO_ROOT))):
                self.assertEqual(script.RESOLVES_LINE.pattern, copy.RESOLVES_LINE.pattern)
                self.assertEqual(script.RESOLVES_VALUE.pattern, copy.RESOLVES_VALUE.pattern)

    # --- the resolved issue's milestone (#935) -------------------------------------------

    def resolving(self, *resolved, sprint_milestone=3, line="**Resolves**: #747"):
        """Sprint #10 with ticket #11 resolving the `resolved` issues on its `line`."""
        body = body_with_owns(f"{self.BRANCH}{line}\n\n## Context\n")
        self.given([issue(10, body=SPRINT, milestone=sprint_milestone),
                    issue(11, body=body, milestone=sprint_milestone), *resolved],
                   links={10: [11]})

    def resolved_writes(self, number=747):
        return [c for c in self.writes() if f"repos/{REPO}/issues/{number}" in c]

    def test_dry_run_prints_the_milestone_it_would_set_on_a_resolved_issue(self):
        self.resolving(reported(747))
        result = self.run_script("10", "11")
        self.assertEqual(result.returncode, 0, result.stderr)
        line = next(line for line in result.stdout.splitlines() if "#747" in line)
        self.assertIn("would set milestone 3 on #747", line)
        self.assertIn("#11", line)
        self.assertEqual(self.writes(), [])
        self.assertIsNone(self.state()["issues"]["747"]["milestone"])

    def test_apply_sets_the_sprint_milestone_on_a_resolved_issue_without_one(self):
        self.resolving(reported(747), reported(748), line="**Resolves**: #747, #748")
        result = self.run_script("--apply", "10", "11")
        self.assertEqual(result.returncode, 0, result.stderr)
        for number in (747, 748):
            self.assertEqual(self.resolved_writes(number),
                             [["api", "-X", "PATCH", f"repos/{REPO}/issues/{number}",
                               "-F", "milestone=3"]])
            self.assertEqual(self.state()["issues"][str(number)]["milestone"]["number"], 3)
            self.assertIn(f"set milestone 3 on #{number}", result.stdout)

    def test_apply_twice_sets_a_resolved_issue_milestone_once(self):
        self.resolving(reported(747))
        self.assertEqual(self.run_script("--apply", "10", "11").returncode, 0)
        second = self.run_script("--apply", "10", "11")
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(len(self.resolved_writes()), 1)

    def test_a_resolved_issue_in_the_sprint_milestone_is_left_quietly(self):
        self.resolving(reported(747, milestone=3))
        result = self.run_script("--apply", "10", "11")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.resolved_writes(), [])
        self.assertNotIn("Warning", result.stderr)

    def test_a_resolved_issue_in_another_milestone_is_warned_never_moved(self):
        """The maintainer's decision of 2026-11-27: report it, never move it (#935)."""
        for args in (("--apply", "10", "11"), ("10", "11")):
            with self.subTest(args=args):
                self.log.write_text("")
                self.resolving(reported(747, milestone=5, title="M05 — Other (v0.5.0)"))
                result = self.run_script(*args)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(self.resolved_writes(), [])
                self.assertEqual(self.state()["issues"]["747"]["milestone"]["number"], 5)
                warning = next(line for line in result.stderr.splitlines()
                               if line.startswith("Warning:"))
                for text in ("#11", "#747", "M05 — Other (v0.5.0)", "M7"):
                    self.assertIn(text, warning)

    def test_a_resolved_issue_that_gains_a_milestone_before_the_write_is_not_changed(self):
        # #991: the issue is read again right before the write, so a milestone set since the
        # first read is never overwritten; another milestone is warned about as before.
        cases = {"another milestone": (5, "M05 — Other (v0.5.0)"),
                 "the sprint's milestone": (3, "M7")}
        for name, (gained, title) in cases.items():
            with self.subTest(case=name):
                self.log.write_text("")
                self.resolving(reported(747))
                self.gains_after_first_read(747, gained, title)
                result = self.run_script("--apply", "10", "11")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(self.resolved_writes(), [])
                self.assertEqual(self.state()["issues"]["747"]["milestone"]["number"], gained)
                warnings = [line for line in result.stderr.splitlines()
                            if line.startswith("Warning:")]
                if gained == 3:
                    self.assertEqual(warnings, [])
                    continue
                self.assertEqual(len(warnings), 1, result.stderr)
                for text in ("#11", "#747", "M05 — Other (v0.5.0)", "M7"):
                    self.assertIn(text, warnings[0])

    def test_a_resolved_issue_closed_or_transferred_before_the_write_is_skipped(self):
        """A close or a transfer between the reads is a skip, not a new milestone (#1045)."""
        cases = {
            "closed": ({"state": "closed"}, "it is closed"),
            "transferred": (
                {"repository_url": "https://api.github.com/repos/acme/elsewhere"},
                "it is in acme/elsewhere, not acme/app"),
        }
        for name, (fields, reason) in cases.items():
            with self.subTest(case=name):
                self.log.write_text("")
                self.resolving(reported(747))
                self.changes_after_first_read(747, **fields)
                result = self.run_script("--apply", "10", "11")
                self.assertEqual(result.returncode, 0, result.stderr)
                reads = [c for c in self.calls()
                         if f"repos/{REPO}/issues/747" in c and "-X" not in c]
                self.assertEqual(len(reads), 2, self.calls())
                self.assertEqual(self.resolved_writes(), [])
                self.assertIsNone(self.state()["issues"]["747"]["milestone"])
                self.assertIn(f"#747 (resolved by #11) is skipped: {reason}", result.stdout)
                self.assertNotIn("set milestone", result.stdout)
                self.assertNotIn("Warning", result.stderr)

    def test_a_closed_resolved_issue_is_skipped_with_a_note(self):
        self.resolving(reported(747, state="closed"))
        result = self.run_script("--apply", "10", "11")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.resolved_writes(), [])
        self.assertIn("#747", result.stdout)
        self.assertIn("closed", result.stdout)

    def test_a_resolved_issue_in_another_repository_is_skipped_with_a_note(self):
        moved = reported(747)
        moved["repository_url"] = "https://api.github.com/repos/acme/elsewhere"
        self.resolving(moved)
        result = self.run_script("--apply", "10", "11")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.resolved_writes(), [])
        self.assertIn("acme/elsewhere", result.stdout)

    def test_a_gh_failure_on_a_resolved_issue_exits_1_naming_both(self):
        self.resolving(reported(747))
        state = self.state()
        state["fail"] = ["747"]
        self.state_file.write_text(json.dumps(state))
        result = self.run_script("--apply", "10", "11")
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("#11", result.stderr)
        self.assertIn("#747", result.stderr)
        self.assertIn("502", result.stderr)

    def test_a_sprint_without_milestone_leaves_resolved_issues_alone(self):
        self.resolving(reported(747), sprint_milestone=None)
        result = self.run_script("--apply", "10", "11")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.resolved_writes(), [])

    def test_a_fenced_resolves_line_names_no_resolved_issue(self):
        self.resolving(reported(747), line="```markdown\n**Resolves**: #747\n```\n")
        result = self.run_script("--apply", "10", "11")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.resolved_writes(), [])
        self.assertNotIn("#747", result.stdout)

    # --- failures and usage --------------------------------------------------------------

    def test_a_gh_failure_on_one_ticket_exits_1_names_it_and_goes_on(self):
        self.given([issue(10, milestone=3), issue(11), issue(12)], fail=[11])
        result = self.run_script("--apply", "10", "11", "12")
        self.assertEqual(result.returncode, 1)
        self.assertIn("#11", result.stderr)
        self.assertIn("502", result.stderr)
        self.assertEqual(self.state()["links"]["10"], ["12"])

    def test_an_unknown_sprint_exits_1(self):
        self.given([issue(11)])
        result = self.run_script("10", "11")
        self.assertEqual(result.returncode, 1)
        self.assertIn("#10", result.stderr)
        self.assertEqual(self.writes(), [])

    def test_usage_errors_exit_2(self):
        self.given([issue(10)])
        for args in ([], ["10"], ["x", "11"], ["10", "10"], ["0", "11"]):
            with self.subTest(args=args):
                self.assertEqual(self.run_script(*args).returncode, 2)
        self.assertEqual(self.calls(), [])

    # --- the repository ------------------------------------------------------------------

    def test_without_github_repo_it_asks_gh_for_the_repository(self):
        for config in ({}, {"github_repo": "{{GITHUB_REPO}}"}):
            with self.subTest(config=config):
                self.configure(config)
                self.log.write_text("")
                self.given([issue(10, milestone=3), issue(11, milestone=3)], repo="other/repo",
                           links={10: [11]})
                result = self.run_script("10", "11")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(self.calls()[0][:2], ["repo", "view"])

    def test_no_call_uses_owner_or_repo_placeholders(self):
        self.given([issue(10, milestone=3), issue(11)])
        self.run_script("--apply", "10", "11")
        self.assertFalse(any("{owner}" in a or "{repo}" in a for c in self.calls() for a in c))

    # --- the command policy --------------------------------------------------------------

    def test_policy_lets_the_lead_apply_but_not_a_read_only_agent(self):
        """Linking and milestoning issues is not a Section 5 gate: the same `gh api` writes are
        allowed when typed, so `--apply` does not ask. A read-only agent cannot run it."""
        config = {"read_only_agents": ["reviewer"]}
        command = "python3 scripts/sprint_issues.py --move --apply 177 171 172"
        self.assertEqual(policy.evaluate(command, config=config, project=None).action, "allow")
        for write in (f"gh api -X POST repos/{REPO}/issues/177/sub_issues -F sub_issue_id=1",
                      f"gh api -X POST repos/{REPO}/issues/177/sub_issues -F sub_issue_id=1 "
                      "-F replace_parent=true",
                      f"gh api -X PATCH repos/{REPO}/issues/171 -F milestone=3",
                      f"gh api -X DELETE repos/{REPO}/issues/177/sub_issue -F sub_issue_id=1"):
            self.assertEqual(policy.evaluate(write, config=config, project=None).action, "allow")
        denied = policy.evaluate("scripts/sprint_issues.py --apply 177 171", config=config,
                                 project=None, agent="reviewer")
        self.assertEqual(denied.action, "deny")


OWNS_BODY = ("**Ticket branch**: `feat/ticket-9.5-sprint-issues`\n\n## Plan note\n"
             "- **Owns**: `scripts/tool.py`, `docs/guide/`, `tests/test_*.py`, "
             "`scripts/shared.py` (the parser), `./scripts/lib/new.py` (new)\n")


class OwnsReaderTest(unittest.TestCase):
    """The one reader of a ticket's `**Owns**:` line is `scripts/lib/owns.py` (#964): the sprint
    scripts and PR Hygiene parse the line through it, and no script keeps a copy."""

    READER = ("OWNS_LINE", "OWN_ITEM", "GENERATED_MIRRORS", "normalize_own_path",
              "is_generated_mirror", "items_overlap", "parse_own_items", "owns_problem",
              "own_items")

    def load(self, name):
        if str(SCRIPT.parent) not in sys.path:
            sys.path.insert(0, str(SCRIPT.parent))
            self.addCleanup(sys.path.remove, str(SCRIPT.parent))
        return importlib.import_module(name)

    def test_it_reads_files_directories_globs_and_scoped_entries(self):
        owns = self.load("lib.owns")
        self.assertIsNone(owns.owns_problem(OWNS_BODY))
        items = owns.own_items(OWNS_BODY)
        self.assertEqual([item["path"] for item in items],
                         ["scripts/tool.py", "docs/guide/", "tests/test_*.py",
                          "scripts/shared.py", "scripts/lib/new.py"])
        self.assertEqual([item["scope"] for item in items],
                         [None, None, None, "the parser", "new"])

    def test_a_missing_or_malformed_line_is_a_problem_and_has_no_items(self):
        owns = self.load("lib.owns")
        cases = [("no plan note", "## Context\nNothing.\n", "## Plan note"),
                 ("no line", "## Plan note\n- Wave 1.\n", "**Owns**:"),
                 ("fenced", "## Plan note\n```\n- **Owns**: `a.py`\n```\n", "**Owns**:"),
                 ("two lines", "## Plan note\n- **Owns**: `a.py`\n- **Owns**: `b.py`\n",
                  "more than one"),
                 ("no backticks", "## Plan note\n- **Owns**: scripts/a.py\n", "malformed"),
                 ("a mirror", "## Plan note\n- **Owns**: `.claude/skills/x/SKILL.md`\n",
                  "generated mirror"),
                 ("absolute", "## Plan note\n- **Owns**: `/etc/passwd`\n", "malformed")]
        for name, body, expected in cases:
            with self.subTest(case=name):
                self.assertIn(expected, owns.owns_problem(body))
                self.assertEqual(owns.own_items(body), [])

    def test_an_owns_line_github_hides_or_shows_as_code_is_no_line(self):
        """#1505: the Owns line is read strictly, so one GitHub hides is never the ticket's."""
        owns = self.load("lib.owns")
        hidden = {"an indented fence": "  ```\n- **Owns**: `a.py`\n  ```\n",
                  "an unclosed fence": "```\n- **Owns**: `a.py`\n",
                  "an HTML comment": "<!--\n- **Owns**: `a.py`\n-->\n",
                  "a fence in an HTML comment": "<!--\n```\n- **Owns**: `a.py`\n```\n-->\n"}
        for name, block in hidden.items():
            with self.subTest(form=name):
                body = f"## Plan note\n{block}"
                self.assertIn("**Owns**:", owns.owns_problem(body))
                self.assertEqual(owns.own_items(body), [])

    def test_a_scope_holding_parentheses_is_read_whole(self):
        """#1633 AC1: a scope with balanced parentheses or a code span holding `(` or `)` keeps
        its whole text, and the next item is still read."""
        owns = self.load("lib.owns")
        cases = {
            "`a.py` (the `exempt()` call), `b.md`":
                [("a.py", "the `exempt()` call"), ("b.md", None)],
            "`a.py` (see (note)), `b.md`": [("a.py", "see (note)"), ("b.md", None)],
            "`a.py` (the `name()` helper), `docs/b/` (guide)":
                [("a.py", "the `name()` helper"), ("docs/b/", "guide")],
            "`a.py` (the `(` opener), `b.md` (the `)` closer), `c.py`":
                [("a.py", "the `(` opener"), ("b.md", "the `)` closer"), ("c.py", None)],
        }
        for text, expected in cases.items():
            with self.subTest(line=text):
                items, error = owns.parse_own_items(text)
                self.assertIsNone(error)
                self.assertEqual([(item["path"], item["scope"]) for item in items], expected)
        items, _ = owns.parse_own_items("`a.py` (see (note)), `b.md`")
        self.assertEqual(items[0]["raw"], "`a.py` (see (note))")

    def test_an_unbalanced_scope_or_an_open_backtick_is_an_error_naming_the_item(self):
        """#1633 AC2: an unbalanced parenthesis or a backtick left open is an error that names
        the item and the problem, never a partial list or the backticks message."""
        owns = self.load("lib.owns")
        cases = {
            "`a.py` (see (note), `b.md`": ("`a.py`", "parenthesis"),
            "`a.py` (note)), `b.md`": ("`a.py`", "parenthesis"),
            "`a.py` (the `exempt() call), `b.md`": ("`a.py`", "backtick"),
            "`a.py`, `b.md": ("b.md", "backtick"),
        }
        for text, (item, problem) in cases.items():
            with self.subTest(line=text):
                items, error = owns.parse_own_items(text)
                self.assertIsNone(items)
                self.assertIn(item, error)
                self.assertIn(problem, error)
                self.assertNotIn("must be backticked", error)

    def test_a_trace_line_with_parenthesised_scopes_names_each_path_with_its_reason(self):
        """#1633 AC3: a `**Trace**:` line with the same scope forms gives each named path the
        line's reason, and a code span inside a scope names no path."""
        owns = self.load("lib.owns")
        body = ("## Plan note\n"
                "- **Owns**: `a.py`\n"
                "- **Trace**: `x.py` (the `exempt()` call), `y.md` (see (note)): reads only\n"
                "- **Trace**: `docs/` (the `name()` helper) and `z.py` - names the module\n")
        self.assertEqual(owns.trace_dispositions(body), [
            {"path": "x.py", "reason": "reads only"},
            {"path": "y.md", "reason": "reads only"},
            {"path": "docs/", "reason": "names the module"},
            {"path": "z.py", "reason": "names the module"},
        ])

    def test_a_changed_path_is_owned_by_a_file_a_directory_a_glob_or_a_scoped_entry(self):
        owns = self.load("lib.owns")
        items = owns.own_items(OWNS_BODY)
        for path in ("scripts/tool.py", "docs/guide/a.md", "docs/guide/deep/b.md",
                     "tests/test_x.py", "scripts/shared.py", "scripts/lib/new.py"):
            with self.subTest(owned=path):
                self.assertTrue(owns.owns_path(items, path))
        for path in ("scripts/tool.pyc", "scripts/other.py", "docs/guide.md", "docs/guide",
                     "tests/deep/test_x.py", "tests/x.py", "scripts/lib/other.py",
                     "src/scripts/tool.py"):
            with self.subTest(outside=path):
                self.assertFalse(owns.owns_path(items, path))

    def test_the_paths_outside_ignore_generated_mirrors_and_keep_tests(self):
        owns = self.load("lib.owns")
        items = owns.own_items(OWNS_BODY)
        changed = ["scripts/tool.py", ".claude/skills/x/SKILL.md", ".grok/agents/reviewer.md",
                   ".agents/policy/tests/test_other.py", "tests/test_x.py", "README.md"]
        self.assertEqual(owns.outside(items, changed),
                         [".agents/policy/tests/test_other.py", "README.md"])
        self.assertEqual(owns.outside(items, []), [])

    def test_the_sprint_scripts_keep_the_names_and_read_through_the_lib(self):
        script = self.load("sprint_issues")
        for name in self.READER:
            with self.subTest(name=name):
                self.assertTrue(hasattr(script, name), f"sprint_issues.{name} is gone")
        for name in ("normalize_own_path", "is_generated_mirror", "items_overlap",
                     "parse_own_items", "owns_problem", "own_items"):
            with self.subTest(function=name):
                self.assertEqual(getattr(script, name).__module__, "lib.owns")

    def test_no_script_keeps_a_copy_of_the_parser(self):
        for name in ("sprint_issues.py", "sprint_sync.py", "sprint_preflight.py",
                     "pr_checks.py"):
            source = (SCRIPT.parent / name).read_text(encoding="utf-8")
            with self.subTest(script=name):
                for copy in ("def parse_own_items", "def owns_problem", "def own_items",
                             "def items_overlap", "OWN_ITEM = ", "OWNS_LINE = "):
                    self.assertFalse(copy in source, f"{name} still holds `{copy}`")
                self.assertTrue(
                    re.search(r"from lib(\.owns import| import [^\n]*\bowns\b)", source),
                    f"{name} does not import the reader from lib.owns")


if __name__ == "__main__":
    unittest.main()
