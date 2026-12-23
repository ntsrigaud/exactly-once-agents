"""Tests for scripts/sprint_sync.py, which fast-forwards the local sprint branch from origin.

The Lead runs it before dispatching each ticket, so no Implementer starts from a stale sprint
branch (`agent-delivery` Section 7). Each test builds a real temporary repository: a bare
remote, the Lead's clone on the sprint branch, and a second clone that moves the remote.

Run: python3 -m unittest discover -s .agents/policy/tests -v
"""
import json
import os
import shutil
import subprocess
import sys
import textwrap
import unittest
from pathlib import Path

from python_fake import write_python_fake
from script_harness import QUIET_GIT, bare_push_target, copy_of_fixture
# Each script runs with its own helper modules, never a `sprint_issues` another test imported
# from the project's scripts, whose CONFIG names the project's `github_repo` (#1618).
from test_sprint_preflight import (
    FAKE_GH, REPO, issue, run_own as run_script, sprint_body, ticket_body, tickets_table,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
SYNC = REPO_ROOT / "scripts" / "sprint_sync.py"
SPRINT = "feat/sprint-9-demo"  # the sprint of ticket_body's `feat/ticket-9.<n>-thing`

# The preflight's fake `gh`, which also lists the pull requests of a head branch: `pulls` in its
# state maps a branch to its pull requests, and a branch named in `fail_pulls` answers HTTP 502.
# Like the REST API it serves `per_page` pull requests a page (30 by default, 100 at most), and
# only the first page unless the call passes `--paginate --slurp`, which prints the list of pages.
FAKE_GH_PULLS = textwrap.dedent('''\
    import json, os, sys
    from urllib.parse import parse_qs, urlsplit
    pulls_endpoint = next((a for a in sys.argv[2:]
                           if a.startswith("repos/") and "/pulls?" in a), None)
    if sys.argv[1:2] == ["api"] and pulls_endpoint:
        state = json.load(open(os.environ["FAKE_GH_STATE"]))
        with open(os.environ["FAKE_GH_LOG"], "a") as f:
            f.write(json.dumps(sys.argv[1:]) + "\\n")
        if any(a in sys.argv for a in ("-X", "--method", "-f", "-F")):
            sys.exit("fake gh: unexpected call " + " ".join(sys.argv[1:]))
        split = urlsplit(pulls_endpoint)
        if split.path != "repos/" + state["repo"] + "/pulls":
            sys.exit("fake gh: wrong endpoint " + pulls_endpoint)
        query = parse_qs(split.query)
        owner = state["repo"].split("/")[0]
        head = query.get("head", [""])[0]
        if query.get("state") != ["all"] or not head.startswith(owner + ":"):
            sys.exit("fake gh: unexpected pulls query " + pulls_endpoint)
        branch = head.split(":", 1)[1]
        if branch in state.get("fail_pulls", []):
            sys.stderr.write("HTTP 502: Bad Gateway\\n")
            sys.exit(1)
        pulls = state.get("pulls", {}).get(branch, [])
        size = min(int(query.get("per_page", ["30"])[0]), 100)
        pages = [pulls[i:i + size] for i in range(0, len(pulls), size)] or [[]]
        if "--paginate" in sys.argv:
            if "--slurp" not in sys.argv:
                sys.exit("fake gh: --paginate without --slurp prints concatenated pages")
            print(json.dumps(pages))
        else:
            print(json.dumps(pages[0]))
        sys.exit(0)
''') + FAKE_GH


def pull(branch, head_sha, base=SPRINT, merged=True, state=None, body="", number=100):
    """A pull request as the REST API lists it: merged, open, or closed unmerged."""
    return {"number": number, "state": state or ("closed" if merged else "open"),
            "merged_at": "2026-11-27T10:00:00Z" if merged else None, "body": body,
            "head": {"ref": branch, "sha": head_sha}, "base": {"ref": base}}


class SprintSyncTest(unittest.TestCase):
    def setUp(self):
        # The repositories below are built once per class and copied for each test.
        self.use(copy_of_fixture(self, self.build))
        for clone in (self.repo, self.other):
            self.git("remote", "set-url", "origin", str(self.remote), cwd=clone)

    def use(self, tmp):
        self.tmp = tmp
        self.env = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1",
                        GIT_AUTHOR_NAME="Test", GIT_AUTHOR_EMAIL="test@example.com",
                        GIT_COMMITTER_NAME="Test", GIT_COMMITTER_EMAIL="test@example.com",
                        **QUIET_GIT)
        self.remote = self.tmp / "remote.git"
        self.repo = self.tmp / "repo"
        self.other = self.tmp / "other"

    def build(self, tmp):
        self.use(tmp)
        bare_push_target(self.remote, env=self.env, branch="main")
        self.git("clone", str(self.remote), str(self.repo), cwd=self.tmp)
        self.commit("README.md", "Readme\n")
        self.git("push", "origin", "main")
        self.git("switch", "-c", "dev")
        self.git("push", "-u", "origin", "dev")
        self.git("switch", "-c", SPRINT)
        self.git("push", "-u", "origin", SPRINT)
        self.git("clone", "-b", SPRINT, str(self.remote), str(self.other), cwd=self.tmp)

    # --- helpers -------------------------------------------------------------------------

    def git(self, *args, cwd=None):
        result = subprocess.run(["git", *args], cwd=cwd or self.repo, env=self.env,
                                capture_output=True, text=True, check=False)
        if result.returncode != 0:
            self.fail(f"git {' '.join(args)} failed: {result.stderr}")
        return result.stdout.strip()

    def commit(self, name, text, cwd=None):
        where = Path(cwd or self.repo)
        (where / name).write_text(text)
        self.git("add", name, cwd=where)
        self.git("commit", "-m", f"change {name}", cwd=where)
        return self.git("rev-parse", "HEAD", cwd=where)

    def merged_upstream(self, name="ticket.txt"):
        """Another checkout moves the sprint branch on the remote, as a merged ticket does."""
        tip = self.commit(name, "merged ticket\n", cwd=self.other)
        self.git("push", "origin", SPRINT, cwd=self.other)
        return tip

    def head(self):
        return self.git("rev-parse", "HEAD")

    def remote_tip(self):
        return self.git("rev-parse", f"refs/heads/{SPRINT}", cwd=self.remote)

    def sync(self, *args, in_process=True):
        """Run the script; in process (script_harness) unless `in_process` is False."""
        if in_process:
            return run_script(SYNC, args, cwd=self.repo, env=self.env)
        return subprocess.run([sys.executable, str(SYNC), *args], cwd=self.repo, env=self.env,
                              capture_output=True, text=True, check=False)

    # --- fast-forward --------------------------------------------------------------------

    def test_fast_forwards_to_the_remote_tip(self):
        tip = self.merged_upstream()
        result = self.sync(in_process=False)  # a real interpreter, end to end
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.head(), tip)
        self.assertEqual(self.git("branch", "--show-current"), SPRINT)
        self.assertEqual((self.repo / "ticket.txt").read_text(), "merged ticket\n")
        self.assertIn("Fast-forwarded", result.stdout)

    def test_up_to_date_changes_nothing(self):
        before = self.head()
        result = self.sync()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.head(), before)
        self.assertIn("up to date", result.stdout)

    def test_untracked_files_do_not_block_the_sync(self):
        tip = self.merged_upstream()
        (self.repo / "notes.txt").write_text("scratch\n")
        result = self.sync()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.head(), tip)
        self.assertTrue((self.repo / "notes.txt").exists())

    def test_never_pushes(self):
        self.merged_upstream()
        before = self.remote_tip()
        self.assertEqual(self.sync().returncode, 0)
        self.assertEqual(self.remote_tip(), before)

    # --- refusals ------------------------------------------------------------------------

    def test_refuses_local_commits_that_origin_lacks(self):
        local = self.commit("local.txt", "local\n")
        result = self.sync()
        self.assertEqual(result.returncode, 1)
        self.assertIn("origin lacks", result.stderr)
        self.assertEqual(self.head(), local)

    def test_refuses_a_branch_that_diverged_from_origin(self):
        self.merged_upstream()
        local = self.commit("local.txt", "local\n")
        result = self.sync()
        self.assertEqual(result.returncode, 1)
        self.assertIn("origin lacks", result.stderr)
        self.assertEqual(self.head(), local)

    def test_refuses_uncommitted_changes_to_tracked_files(self):
        self.merged_upstream()
        before = self.head()
        (self.repo / "README.md").write_text("edited\n")
        result = self.sync()
        self.assertEqual(result.returncode, 1)
        self.assertIn("uncommitted changes", result.stderr)
        self.assertEqual(self.head(), before)
        self.assertEqual((self.repo / "README.md").read_text(), "edited\n")

    def test_refuses_staged_changes(self):
        self.merged_upstream()
        (self.repo / "staged.txt").write_text("staged\n")
        self.git("add", "staged.txt")
        result = self.sync()
        self.assertEqual(result.returncode, 1)
        self.assertIn("uncommitted changes", result.stderr)

    def test_refuses_when_not_on_a_sprint_branch(self):
        for branch in ("dev", "main", "feat/ticket-1.1-thing", "feat/sprint-x"):
            with self.subTest(branch=branch):
                self.git("switch", "-C", branch, SPRINT)
                before = self.head()
                result = self.sync()
                self.assertEqual(result.returncode, 1)
                self.assertIn("not a sprint branch", result.stderr)
                self.assertEqual(self.head(), before)

    def test_refuses_a_detached_head(self):
        self.git("switch", "--detach", SPRINT)
        result = self.sync()
        self.assertEqual(result.returncode, 1)
        self.assertIn("not a sprint branch", result.stderr)

    def test_refuses_a_sprint_branch_missing_on_origin(self):
        self.git("switch", "-c", "feat/sprint-2-later")
        result = self.sync()
        self.assertEqual(result.returncode, 1)
        self.assertIn("does not exist", result.stderr)

    # --- the preflight (--issue) ----------------------------------------------------------

    def preflight_copy(self, sprint_labels=("sprint",), extra=(), links=("1", "2", "3"),
                       fail=()):
        """A copy of the scripts with its own config, and a fake `gh` serving sprint #10.

        `extra` adds issues to the fake; `links` lists the sprint's sub-issues; reading an issue
        numbered in `fail` answers HTTP 502.
        """
        tool = self.tmp / "tool"
        (tool / "scripts").mkdir(parents=True)
        for name in ("sprint_sync.py", "sprint_preflight.py", "sprint_issues.py",
                     "agents_clean.py", "agent_merge.py", "owns_trace.py"):
            shutil.copy(SYNC.parent / name, tool / "scripts" / name)
        shutil.copytree(SYNC.parent / "lib", tool / "scripts" / "lib")
        (tool / ".agents").mkdir()
        (tool / ".agents" / "config.json").write_text(json.dumps(
            {"github_repo": REPO, "delivery_mode": "delegated", "max_parallel_implementers": 3}))
        (self.tmp / "bin").mkdir()
        write_python_fake(self.tmp / "bin" / "gh", FAKE_GH_PULLS)
        sprint = issue(10, sprint_body(), labels=sprint_labels)
        tickets = [issue(n, ticket_body(n)) for n in (1, 2, 3)]
        state = {"repo": REPO,
                 "issues": {str(i["number"]): i for i in (sprint, *tickets, *extra)},
                 "links": {"10": list(links)}, "fail": list(fail), "pulls": {},
                 "fail_pulls": []}
        (self.tmp / "state.json").write_text(json.dumps(state))
        (self.tmp / "gh.log").write_text("")
        env = dict(self.env, PATH=f"{self.tmp / 'bin'}{os.pathsep}{os.environ['PATH']}",
                   FAKE_GH_STATE=str(self.tmp / "state.json"),
                   FAKE_GH_LOG=str(self.tmp / "gh.log"))
        return tool / "scripts" / "sprint_sync.py", env

    def test_issue_runs_the_preflight_then_fast_forwards(self):
        tip = self.merged_upstream()
        script, env = self.preflight_copy()
        result = run_script(script, ["--issue", "10"], cwd=self.repo, env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Preflight of sprint #10 passed", result.stdout)
        self.assertIn("Fast-forwarded", result.stdout)
        self.assertEqual(self.head(), tip)

    def test_issue_refuses_before_fetching_when_the_preflight_fails(self):
        self.merged_upstream()
        before = self.head()
        tracked = self.git("rev-parse", f"refs/remotes/origin/{SPRINT}")
        script, env = self.preflight_copy(sprint_labels=("sprint", "proposed"))
        result = subprocess.run([sys.executable, str(script), "--issue", "10"], cwd=self.repo,
                                env=env, capture_output=True, text=True, timeout=60,
                                check=False)  # a real interpreter, end to end
        self.assertEqual(result.returncode, 1)
        self.assertIn("`proposed`", result.stderr)
        self.assertIn("preflight", result.stderr)
        self.assertEqual(self.head(), before)
        # Nothing was fetched: origin/<sprint> still names the commit it named before.
        self.assertEqual(self.git("rev-parse", f"refs/remotes/origin/{SPRINT}"), tracked)

    def test_dispatch_refuses_a_listed_ticket_that_is_not_a_sub_issue(self):
        """#1124: a ticket added to the table by hand skipped every check, `proposed` too, so
        the preflight refuses every dispatch of the sprint until it is linked."""
        self.merged_upstream()
        before = self.head()
        script, env = self.preflight_copy(links=("1", "2"))
        heads = self.remote_heads()
        result = subprocess.run([sys.executable, str(script), "--issue", "10", "--ticket", "1"],
                                cwd=self.repo, env=env, capture_output=True, text=True,
                                timeout=60, check=False)  # a real interpreter, end to end
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("#3", result.stderr)
        self.assertIn("not a sub-issue of sprint #10", result.stderr)
        self.assertIn("python3 scripts/sprint_issues.py --apply 10 3", result.stderr)
        self.assertIn("preflight", result.stderr)
        self.assertEqual(self.remote_heads(), heads)
        self.assertEqual(self.head(), before)

    # --- the ticket branch at dispatch (--ticket) ------------------------------------------

    def remote_heads(self):
        listed = self.git("for-each-ref", "--format=%(refname)", "refs/heads", cwd=self.remote)
        return set(listed.splitlines())

    def remote_branch(self, name):
        found = subprocess.run(["git", "rev-parse", "--verify", "--quiet", f"refs/heads/{name}"],
                               cwd=self.remote, env=self.env, capture_output=True, text=True,
                               check=False)
        return found.stdout.strip() or None

    def test_ticket_refuses_dispatch_when_it_overlaps_a_started_sibling(self):
        self.merged_upstream()
        overlap = "scripts/collision.py"
        self.git("push", "origin", f"{self.head()}:refs/heads/feat/ticket-9.1-thing")
        t1 = issue(1, ticket_body(1, owns=overlap))
        t2 = issue(2, ticket_body(2, owns=overlap))
        script, env = self.preflight_copy(extra=(), links=("1", "2"))
        state = json.loads((self.tmp / "state.json").read_text())
        state["issues"]["1"] = t1
        state["issues"]["2"] = t2
        (self.tmp / "state.json").write_text(json.dumps(state))
        before, heads = self.head(), self.remote_heads()
        result = subprocess.run([sys.executable, str(script), "--issue", "10", "--ticket", "2"],
                                cwd=self.repo, env=env, capture_output=True, text=True,
                                timeout=60, check=False)
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("overlaps #1", result.stderr)
        self.assertEqual(self.remote_heads(), heads)
        self.assertEqual(self.head(), before)

    def overlapping_sibling(self, pulls=(), fail_pulls=False, moved=False, older=0):
        """Ticket #1 started on origin with the pull requests `pulls`; #2 owns a path #1 owns.

        Each item of `pulls` is the keyword arguments of `pull` for #1's branch at its pushed
        head. `moved` then pushes one more commit to that branch, so the remote head is past
        the head of those pull requests. `older` puts that many pull requests merged at the
        head before them, as the API lists newer ones first. An open pull request in `pulls`
        is placed after those on purpose, so a full page of them leaves it past the first
        page. Returns the script and its environment.
        """
        self.merged_upstream()
        overlap = "scripts/collision.py"
        branch = "feat/ticket-9.1-thing"
        start = self.head()
        self.git("push", "origin", f"{start}:refs/heads/{branch}")
        script, env = self.preflight_copy(links=("1", "2"))
        state = json.loads((self.tmp / "state.json").read_text())
        state["issues"]["1"] = issue(1, ticket_body(1, owns=overlap))
        state["issues"]["2"] = issue(2, ticket_body(2, owns=overlap))
        # #2 is in a later wave than #1, so only the dispatch check can refuse the overlap.
        table = tickets_table([(3, 1), (2, "2 (after 9.1)")])
        state["issues"]["10"] = issue(10, sprint_body(table), labels=("sprint",))
        state["pulls"] = {branch: [pull(branch, start) for _ in range(older)]
                          + [pull(branch, start, **case) for case in pulls]}
        state["fail_pulls"] = [branch] if fail_pulls else []
        (self.tmp / "state.json").write_text(json.dumps(state))
        if moved:
            self.git("switch", "--quiet", "--detach", start, cwd=self.other)
            later = self.commit("later.txt", "after the merge\n", cwd=self.other)
            self.git("push", "origin", f"{later}:refs/heads/{branch}", cwd=self.other)
            self.git("switch", "--quiet", SPRINT, cwd=self.other)
        return script, env

    def dispatch_two(self, script, env):
        return subprocess.run([sys.executable, str(script), "--issue", "10", "--ticket", "2"],
                              cwd=self.repo, env=env, capture_output=True, text=True,
                              timeout=60, check=False)  # a real interpreter, end to end

    def test_a_sibling_merged_at_its_remote_head_does_not_block_dispatch(self):
        # #937 item 1: the issue stays open until the sprint PR merges and only the maintainer
        # deletes the merged branch, so the merge, not the branch, ends the sibling's work.
        script, env = self.overlapping_sibling(pulls=({"merged": True},))
        result = self.dispatch_two(script, env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("overlaps", result.stderr)
        self.assertEqual(self.remote_branch("feat/ticket-9.2-thing"), self.remote_tip())

    def test_a_sibling_not_merged_at_its_remote_head_still_blocks_dispatch(self):
        cases = {
            "an open pull request": {"pulls": ({"merged": False},)},
            "a merged and an open pull request": {
                "pulls": ({"merged": True}, {"merged": False})},
            "a remote head past the merged head": {"pulls": ({"merged": True},),
                                                   "moved": True},
            "closed without merging": {"pulls": ({"merged": False, "state": "closed"},)},
            "merged into another base": {"pulls": ({"merged": True, "base": "dev"},)},
            "no pull request": {"pulls": ()},
        }
        for name, case in cases.items():
            with self.subTest(case=name):
                self.setUp()
                script, env = self.overlapping_sibling(**case)
                before, heads = self.head(), self.remote_heads()
                result = self.dispatch_two(script, env)
                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn("overlaps #1", result.stderr)
                self.assertEqual(self.remote_heads(), heads)
                self.assertEqual(self.head(), before)

    def test_an_open_pull_request_past_the_first_page_still_blocks_dispatch(self):
        # #979: a sibling with more than 100 pull requests from its head is judged on all of
        # them, so an open one on the second page still means work in flight.
        script, env = self.overlapping_sibling(pulls=({"merged": False},), older=100)
        before, heads = self.head(), self.remote_heads()
        result = self.dispatch_two(script, env)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("overlaps #1", result.stderr)
        self.assertEqual(self.remote_heads(), heads)
        self.assertEqual(self.head(), before)

    def test_the_pull_request_lookup_url_encodes_the_head(self):
        # #979: the `head=<owner>:<branch>` value is URL-encoded in the query, so a branch name
        # can never add a query parameter or change the one it is in.
        script, env = self.overlapping_sibling(pulls=({"merged": True},))
        self.assertEqual(self.dispatch_two(script, env).returncode, 0)
        calls = [json.loads(line) for line in (self.tmp / "gh.log").read_text().splitlines()]
        queries = [arg.split("?", 1)[1] for call in calls for arg in call
                   if arg.startswith("repos/") and "/pulls?" in arg]
        owner = REPO.split("/")[0]
        heads = [part for query in queries for part in query.split("&")
                 if part.startswith("head=")]
        self.assertEqual(len(heads), len(queries), calls)
        # The sibling's lookup; the dispatched ticket's own lookup (#1477) is encoded too.
        self.assertIn(f"head={owner}%3Afeat%2Fticket-9.1-thing", heads)
        for head in heads:
            self.assertRegex(head, rf"^head={owner}%3A[^/:]+$")

    def test_a_failed_pull_request_lookup_refuses_dispatch(self):
        script, env = self.overlapping_sibling(pulls=({"merged": True},), fail_pulls=True)
        before, heads = self.head(), self.remote_heads()
        result = self.dispatch_two(script, env)
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("#1", result.stderr)
        self.assertIn("HTTP 502", result.stderr)
        self.assertIn("nothing was synced or pushed", result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertEqual(self.remote_heads(), heads)
        self.assertEqual(self.head(), before)

    def test_ticket_pushes_its_branch_at_the_sprint_tip(self):
        tip = self.merged_upstream()
        script, env = self.preflight_copy()
        result = subprocess.run([sys.executable, str(script), "--issue", "10", "--ticket", "2"],
                                cwd=self.repo, env=env, capture_output=True, text=True,
                                timeout=60, check=False)  # a real interpreter, end to end
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Fast-forwarded", result.stdout)
        self.assertIn("feat/ticket-9.2-thing", result.stdout)
        self.assertEqual(self.remote_branch("feat/ticket-9.2-thing"), tip)
        # The sprint branch is untouched on origin and stays checked out locally.
        self.assertEqual(self.remote_tip(), tip)
        self.assertEqual(self.git("branch", "--show-current"), SPRINT)
        self.assertEqual(self.git("branch", "--list", "feat/ticket-9.2-thing"), "")

    def test_ticket_whose_branch_exists_pushes_nothing(self):
        start = self.head()
        self.git("push", "origin", f"{start}:refs/heads/feat/ticket-9.2-thing")
        tip = self.merged_upstream()
        script, env = self.preflight_copy()
        result = run_script(script, ["--issue", "10", "--ticket", "2"], cwd=self.repo, env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("already exists", result.stdout)
        self.assertIn("feat/ticket-9.2-thing", result.stdout)
        self.assertEqual(self.remote_branch("feat/ticket-9.2-thing"), start)
        self.assertEqual(self.head(), tip)

    # --- a split ticket (#1477) ----------------------------------------------------------

    EARLIER = "feat/ticket-9.2-thing"
    LETTERED = "feat/ticket-9.2b-thing"

    def split_ticket(self, line_branch, pulls):
        """Ticket #2's first PR came from EARLIER, still on origin; its line names
        `line_branch`. Each item of `pulls` is the keyword arguments of `pull` for EARLIER at
        its pushed head. Returns the script, its environment, and EARLIER's head."""
        start = self.head()
        self.git("push", "origin", f"{start}:refs/heads/{self.EARLIER}")
        self.merged_upstream()
        script, env = self.preflight_copy()
        state = json.loads((self.tmp / "state.json").read_text())
        body = ticket_body(2).replace(self.EARLIER, line_branch)
        state["issues"]["2"] = issue(2, body)
        state["pulls"] = {self.EARLIER: [pull(self.EARLIER, start, **case) for case in pulls]}
        (self.tmp / "state.json").write_text(json.dumps(state))
        return script, env, start

    def test_a_line_naming_a_branch_merged_as_refs_is_refused(self):
        # #1477: the line still named the merged 82.1 branch, so the dispatch pushed nothing
        # and the 82.1b Implementer found no branch of its own on origin.
        script, env, start = self.split_ticket(
            self.EARLIER, ({"merged": True, "body": "Context\n\nRefs #2", "number": 74},))
        before, heads = self.head(), self.remote_heads()
        result = self.dispatch_two(script, env)
        self.assertEqual(result.returncode, 1, result.stdout)
        for text in ("#2", self.EARLIER, "#74", "Refs #2", SPRINT, "lettered",
                     "python3 scripts/sprint_sync.py --issue 10 --ticket 2",
                     "nothing was synced or pushed"):
            self.assertIn(text, result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertEqual(self.remote_heads(), heads)
        self.assertEqual(self.remote_branch(self.EARLIER), start)
        self.assertEqual(self.head(), before)

    def test_a_line_naming_a_branch_without_a_merged_refs_pr_is_dispatched(self):
        cases = {
            "no pull request": (),
            "a merged closing pull request": ({"merged": True, "body": "Closes #2"},),
            "a merged pull request for another ticket": ({"merged": True, "body": "Refs #3"},),
            "merged into another base": ({"merged": True, "body": "Refs #2", "base": "dev"},),
            "an open refs pull request": ({"merged": False, "body": "Refs #2"},),
        }
        for name, pulls in cases.items():
            with self.subTest(case=name):
                self.setUp()
                script, env, start = self.split_ticket(self.EARLIER, pulls)
                result = self.dispatch_two(script, env)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("already exists", result.stdout)
                self.assertEqual(self.remote_branch(self.EARLIER), start)

    def test_a_line_moved_to_the_lettered_branch_pushes_it_at_the_sprint_tip(self):
        # #1477 AC3: once the line names the next lettered branch, the merged `Refs` PR of the
        # earlier branch no longer matters and the dispatch pushes the new branch as usual.
        script, env, start = self.split_ticket(
            self.LETTERED, ({"merged": True, "body": "Refs #2", "number": 74},))
        result = self.dispatch_two(script, env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"Pushed {self.LETTERED}", result.stdout)
        self.assertEqual(self.remote_branch(self.LETTERED), self.remote_tip())
        self.assertEqual(self.remote_branch(self.EARLIER), start)

    def test_a_table_the_overlap_check_cannot_read_refuses_dispatch(self):
        # #1343 AC5: without the `Issues` column, or with a row naming no issue, the same-wave
        # ownership check skipped those tickets and the dispatch went ahead.
        cases = {
            "no Issues column": (("| Issues |", "| Issue |"), ("1", "2", "3"),
                                 "the `## Tickets` table has no `Issues` column"),
            "a row naming no issue": (("| #3 |", "| tbd |"), ("1", "2"), "row '9.3 Thing'"),
        }
        for name, ((old, new), links, expected) in cases.items():
            with self.subTest(case=name):
                self.setUp()
                self.merged_upstream()
                script, env = self.preflight_copy(links=links)
                state = json.loads((self.tmp / "state.json").read_text())
                body = sprint_body().replace(old, new, 1)
                state["issues"]["10"] = issue(10, body, labels=("sprint",))
                (self.tmp / "state.json").write_text(json.dumps(state))
                before, heads = self.head(), self.remote_heads()
                result = self.dispatch_two(script, env)
                self.assertEqual(result.returncode, 1, result.stdout)
                for text in (expected, "preflight of sprint #10 failed"):
                    self.assertIn(text, result.stderr)
                self.assertEqual(self.remote_heads(), heads)
                self.assertEqual(self.head(), before)

    def test_ticket_refusals_push_nothing_and_change_nothing(self):
        cases = {
            "outside the sprint": (issue(4, ticket_body(4)), ("1", "2", "3"),
                                   "not a sub-issue of sprint #10"),
            "closed": (issue(4, ticket_body(4), state="closed"), ("1", "2", "3", "4"),
                       "closed"),
            "no branch line": (issue(4, "## Context\nNo branch.\n"), ("1", "2", "3", "4"),
                               "**Ticket branch**:"),
            "a sprint branch": (issue(4, f"**Ticket branch**: `{SPRINT}`\n"),
                                ("1", "2", "3", "4"), "**Ticket branch**:"),
            "dev": (issue(4, "**Ticket branch**: `dev`\n"), ("1", "2", "3", "4"),
                    "**Ticket branch**:"),
        }
        self.merged_upstream()
        before, heads = self.head(), self.remote_heads()
        for name, (ticket, links, reason) in cases.items():
            with self.subTest(case=name):
                shutil.rmtree(self.tmp / "tool", ignore_errors=True)
                shutil.rmtree(self.tmp / "bin", ignore_errors=True)
                script, env = self.preflight_copy(extra=(ticket,), links=links)
                result = run_script(script, ["--issue", "10", "--ticket", "4"], cwd=self.repo,
                                    env=env)
                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn(reason, result.stderr)
                self.assertIn("#4", result.stderr)
                self.assertEqual(self.remote_heads(), heads)
                self.assertEqual(self.head(), before)

    def test_ticket_that_gh_cannot_read_is_refused(self):
        # #7 is a sub-issue of the sprint, so the refusal is gh's failed read of #7 itself, not
        # the sub-issue check (#794).
        script, env = self.preflight_copy(extra=(issue(7, ticket_body(7)),),
                                          links=("1", "2", "3", "7"), fail=("7",))
        before, heads = self.head(), self.remote_heads()
        result = run_script(script, ["--issue", "10", "--ticket", "7"], cwd=self.repo, env=env)
        self.assertEqual(result.returncode, 1)
        self.assertIn("#7", result.stderr)
        self.assertIn("HTTP 502", result.stderr)
        self.assertNotIn("not a sub-issue", result.stderr)
        self.assertEqual(self.remote_heads(), heads)
        self.assertEqual(self.head(), before)

    def test_ticket_of_another_sprint_is_refused_naming_both(self):
        # A ticket branch of sprint 8 dispatched from sprint 9 would start from the wrong
        # sprint's tip (#794).
        self.merged_upstream()
        before, heads = self.head(), self.remote_heads()
        stray = issue(4, ticket_body(4).replace("feat/ticket-9.4", "fix/ticket-8.4"))
        script, env = self.preflight_copy(extra=(stray,), links=("1", "2", "3", "4"))
        result = run_script(script, ["--issue", "10", "--ticket", "4"], cwd=self.repo, env=env)
        self.assertEqual(result.returncode, 1, result.stdout)
        for text in ("#4", "fix/ticket-8.4-thing", "sprint 8", SPRINT, "sprint 9"):
            self.assertIn(text, result.stderr)
        self.assertEqual(self.remote_heads(), heads)
        self.assertEqual(self.head(), before)

    def test_a_failing_ticket_push_exits_1_with_gits_message(self):
        self.merged_upstream()
        hook = self.remote / "hooks" / "pre-receive"
        hook.write_text("#!/bin/sh\necho 'ticket pushes are closed' >&2\nexit 1\n")
        hook.chmod(0o755)
        heads = self.remote_heads()
        script, env = self.preflight_copy()
        result = run_script(script, ["--issue", "10", "--ticket", "2"], cwd=self.repo, env=env)
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("git push", result.stderr)
        self.assertIn("pre-receive hook declined", result.stderr)
        self.assertEqual(self.remote_heads(), heads)

    def test_a_failing_ticket_ls_remote_exits_1_with_gits_message(self):
        # A git on PATH that fails only the probe for the ticket branch, as a network error
        # would after the sprint branch's fetch.
        real = shutil.which("git", path=self.env.get("PATH"))
        fake = "\n".join([
            "import subprocess, sys",
            "args = sys.argv[1:]",
            "if 'ls-remote' in args and any('/ticket-' in a for a in args):",
            "    sys.stderr.write('fatal: unable to access origin: Could not resolve host\\n')",
            "    sys.exit(128)",
            f"sys.exit(subprocess.run([{real!r}, *args]).returncode)",
            ""])
        tip = self.merged_upstream()
        heads = self.remote_heads()
        script, env = self.preflight_copy()
        write_python_fake(self.tmp / "bin" / "git", fake)
        result = subprocess.run([sys.executable, str(script), "--issue", "10", "--ticket", "2"],
                                cwd=self.repo, env=env, capture_output=True, text=True,
                                timeout=60, check=False)  # a real interpreter, end to end
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("git ls-remote", result.stderr)
        self.assertIn("Could not resolve host", result.stderr)
        self.assertEqual(self.remote_heads(), heads)
        self.assertEqual(self.head(), tip)

    def test_no_ticket_pushes_no_branch(self):
        self.merged_upstream()
        heads = self.remote_heads()
        script, env = self.preflight_copy()
        result = run_script(script, ["--issue", "10"], cwd=self.repo, env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.remote_heads(), heads)

    def test_ticket_needs_the_sprint_issue_and_an_issue_number(self):
        self.assertEqual(self.sync("--ticket", "2").returncode, 2)
        for value in ("x", "0"):
            with self.subTest(value=value):
                self.assertEqual(self.sync("--issue", "10", "--ticket", value).returncode, 2)

    def test_the_ticket_push_names_its_refspec_and_never_forces(self):
        source = SYNC.read_text(encoding="utf-8")
        self.assertIn(':refs/heads/{', source)
        self.assertNotIn("--force", source)
        self.assertNotIn('"-f"', source)
        self.assertNotIn("+{", source.split("def push_ticket_branch", 1)[1])

    # --- a patch sprint (#1606) ----------------------------------------------------------

    PATCH_TICKET = "fix/patch-thing-2"

    def patch_sprint_copy(self, sibling=None):
        """Sprint #10 as a patch sprint, without a `**Sprint branch**:` line, whose ticket #2
        names the `<type>/<slug>` branch PATCH_TICKET. `sibling`, an Owns path, makes #1 a
        patch ticket on `fix/patch-thing-1` that owns it too, in an earlier wave than #2.
        Returns the script and its environment."""
        script, env = self.preflight_copy()
        state = json.loads((self.tmp / "state.json").read_text())
        table = tickets_table([(3, 1), (2, "2 (after 9.1)")]) if sibling else None
        body = sprint_body(table).replace("**Sprint branch**: `feat/sprint-9-thing`\n", "")
        state["issues"]["10"] = issue(10, body, labels=("sprint",))
        for number in (1, 2) if sibling else (2,):
            ticket = ticket_body(number, owns=sibling)
            state["issues"][str(number)] = issue(number, ticket.replace(
                f"feat/ticket-9.{number}-thing", f"fix/patch-thing-{number}"))
        if sibling:
            state["links"]["10"] = ["1", "2"]
        (self.tmp / "state.json").write_text(json.dumps(state))
        return script, env

    def merged_into_dev(self):
        """Another checkout moves dev on the remote, as a merged patch ticket does."""
        self.git("switch", "--quiet", "dev", cwd=self.other)
        tip = self.commit("patch.txt", "merged patch\n", cwd=self.other)
        self.git("push", "origin", "dev", cwd=self.other)
        self.git("switch", "--quiet", SPRINT, cwd=self.other)
        return tip

    def test_a_patch_sprint_dispatches_from_dev(self):
        # #1606 AC1: the preflight, the fast-forward of dev, and the ticket branch at its tip.
        sprint_tip = self.remote_tip()
        tip = self.merged_into_dev()
        self.git("switch", "--quiet", "dev")
        script, env = self.patch_sprint_copy()
        result = self.dispatch_two(script, env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Preflight of sprint #10 passed", result.stdout)
        self.assertIn("Fast-forwarded dev", result.stdout)
        self.assertIn(f"Pushed {self.PATCH_TICKET}", result.stdout)
        self.assertEqual(self.head(), tip)
        self.assertEqual(self.git("branch", "--show-current"), "dev")
        self.assertEqual(self.remote_branch(self.PATCH_TICKET), tip)
        self.assertEqual(self.remote_branch("dev"), tip)
        self.assertEqual(self.remote_tip(), sprint_tip)
        self.assertEqual(self.git("branch", "--list", self.PATCH_TICKET), "")

    def test_a_patch_sprint_issue_alone_fast_forwards_dev(self):
        tip = self.merged_into_dev()
        self.git("switch", "--quiet", "dev")
        heads = self.remote_heads()
        script, env = self.patch_sprint_copy()
        result = run_script(script, ["--issue", "10"], cwd=self.repo, env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Fast-forwarded dev", result.stdout)
        self.assertEqual(self.head(), tip)
        self.assertEqual(self.remote_heads(), heads)

    def test_a_patch_ticket_whose_branch_exists_pushes_nothing(self):
        start = self.head()
        self.git("push", "origin", f"{start}:refs/heads/{self.PATCH_TICKET}")
        tip = self.merged_into_dev()
        self.git("switch", "--quiet", "dev")
        script, env = self.patch_sprint_copy()
        result = run_script(script, ["--issue", "10", "--ticket", "2"], cwd=self.repo, env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("already exists", result.stdout)
        self.assertEqual(self.remote_branch(self.PATCH_TICKET), start)
        self.assertEqual(self.head(), tip)

    def test_a_patch_sibling_merged_into_dev_at_its_head_does_not_block_dispatch(self):
        # As on a sprint branch (#937), but the PRs of a patch sprint go into dev.
        start = self.head()
        self.git("push", "origin", f"{start}:refs/heads/fix/patch-thing-1")
        self.git("switch", "--quiet", "dev")
        # The refusal runs first: the dispatch that passes pushes the ticket branch.
        cases = {"merged into the sprint branch": (SPRINT, 1), "merged into dev": ("dev", 0)}
        for name, (base, status) in cases.items():
            with self.subTest(case=name):
                shutil.rmtree(self.tmp / "tool", ignore_errors=True)
                shutil.rmtree(self.tmp / "bin", ignore_errors=True)
                script, env = self.patch_sprint_copy(sibling="scripts/collision.py")
                state = json.loads((self.tmp / "state.json").read_text())
                state["pulls"] = {"fix/patch-thing-1": [pull("fix/patch-thing-1", start,
                                                             base=base)]}
                (self.tmp / "state.json").write_text(json.dumps(state))
                result = self.dispatch_two(script, env)
                self.assertEqual(result.returncode, status, result.stdout + result.stderr)
                if status:
                    self.assertIn("overlaps #1", result.stderr)
                    self.assertIsNone(self.remote_branch(self.PATCH_TICKET))
                else:
                    self.assertEqual(self.remote_branch(self.PATCH_TICKET), start)

    def test_a_patch_sprint_refuses_off_dev_and_names_it(self):
        # #1606 AC2: refused before anything changes, the fetch of dev included.
        self.merged_into_dev()
        script, env = self.patch_sprint_copy()
        for where in (SPRINT, "main", "a detached HEAD"):
            with self.subTest(checkout=where):
                if where == "a detached HEAD":
                    self.git("switch", "--quiet", "--detach", SPRINT)
                else:
                    self.git("switch", "--quiet", where)
                before, heads = self.head(), self.remote_heads()
                tracked = self.git("rev-parse", "refs/remotes/origin/dev")
                result = run_script(script, ["--issue", "10", "--ticket", "2"], cwd=self.repo,
                                    env=env)
                self.assertEqual(result.returncode, 1, result.stdout)
                for text in ("patch sprint", where, "switch to dev",
                             "nothing was synced or pushed"):
                    self.assertIn(text, result.stderr)
                self.assertNotIn("Traceback", result.stderr)
                self.assertEqual(self.head(), before)
                self.assertEqual(self.remote_heads(), heads)
                self.assertEqual(self.git("rev-parse", "refs/remotes/origin/dev"), tracked)

    def test_a_sprint_with_a_branch_line_still_refuses_dev(self):
        # #1606 AC3: only a sprint without the line is dispatched from dev.
        self.git("switch", "--quiet", "dev")
        before, heads = self.head(), self.remote_heads()
        script, env = self.preflight_copy()
        result = self.dispatch_two(script, env)
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("dev is not a sprint branch", result.stderr)
        self.assertEqual(self.head(), before)
        self.assertEqual(self.remote_heads(), heads)

    def test_issue_must_be_an_issue_number(self):
        for value in ("x", "0"):
            with self.subTest(value=value):
                self.assertEqual(self.sync("--issue", value).returncode, 2)

    # --- usage ---------------------------------------------------------------------------

    def test_help_and_usage_errors(self):
        self.assertEqual(self.sync("--help").returncode, 0)
        self.assertEqual(self.sync("--no-such-option").returncode, 2)

    def test_it_never_merges_or_pulls(self):
        # `git merge` is a local merge into a persistent branch, which the command policy
        # denies (AGENTS.md: No Local Merges); the fast-forward is a checked `reset --keep`.
        source = SYNC.read_text(encoding="utf-8")
        self.assertNotIn('"merge",', source)
        self.assertNotIn('"pull"', source)
        self.assertIn('"reset", "--keep"', source)


if __name__ == "__main__":
    unittest.main()
