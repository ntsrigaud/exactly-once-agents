"""Tests for scripts/agent_threads.py, the inline review thread helper (agent-delivery §4).

A fake `gh` on PATH serves GraphQL pages of review threads (and of one thread's comments) keyed by
cursor, and records the REST reply it receives, so listing, pagination, and replies can be
exercised without GitHub.

Run: python3 -m unittest discover -s .agents/policy/tests -v
"""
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
from script_harness import run_script

REPO_ROOT = Path(__file__).resolve().parents[3]
HELPER = REPO_ROOT / "scripts" / "agent_threads.py"

FAKE_GH = textwrap.dedent('''\
    import json, os, sys
    args = sys.argv[1:]
    scenario = json.load(open(os.environ["FAKE_GH_SCENARIO"]))
    stdin = "" if sys.stdin.isatty() else sys.stdin.read()
    with open(os.environ["FAKE_GH_LOG"], "a") as f:
        f.write(json.dumps({"args": args, "stdin": stdin}) + "\\n")
    if scenario.get("fail"):
        sys.exit(scenario["fail"])
    fields = {}
    for flag, value in zip(args, args[1:]):
        if flag in ("-f", "-F", "--raw-field", "--field"):
            key, _, val = value.partition("=")
            fields[key] = val
    if args[:2] == ["api", "graphql"]:
        if "thread" in fields:
            page = scenario["comments"][fields["thread"] + "|" + fields.get("after", "")]
            print(json.dumps({"data": {"node": {"comments": page}}}))
        else:
            page = scenario["threads"][fields.get("after", "")]
            print(json.dumps({"data": {"repository": {"pullRequest": {"reviewThreads": page}}}}))
    elif args[:3] == ["api", "--method", "POST"] and args[3].endswith("/replies"):
        print(json.dumps({"id": 9001, "html_url": "https://github.example/r/9001"}))
    else:
        sys.exit("fake gh: unexpected call " + " ".join(args))
''')


def comment(cid, login="maintainer", body="Please rename this.", when="2026-10-01T10:00:00Z"):
    return {"fullDatabaseId": str(cid), "author": {"login": login}, "body": body,
            "createdAt": when, "url": f"https://github.example/c/{cid}"}


def thread(tid, comments, resolved=False, path="scripts/a.py", line=7, more=None):
    return {"id": tid, "path": path, "line": line, "isResolved": resolved, "isOutdated": False,
            "comments": {"pageInfo": {"hasNextPage": more is not None, "endCursor": more},
                         "nodes": comments}}


def page(threads, after=None):
    return {"pageInfo": {"hasNextPage": after is not None, "endCursor": after},
            "nodes": threads}


class AgentThreadsTest(unittest.TestCase):
    def run_helper(self, scenario, *args, stdin=None):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        (tmp / "bin").mkdir()
        write_python_fake(tmp / "bin" / "gh", FAKE_GH)
        (tmp / "scenario.json").write_text(json.dumps(scenario))
        log = tmp / "gh.log"
        log.write_text("")
        self.tmp = tmp
        env = {**os.environ, "PATH": f"{tmp / 'bin'}{os.pathsep}{os.environ['PATH']}",
               "FAKE_GH_SCENARIO": str(tmp / "scenario.json"), "FAKE_GH_LOG": str(log)}
        result = run_script(HELPER, args, env=env, input=stdin or "")
        lines = [json.loads(line) for line in result.stdout.splitlines()]
        calls = [json.loads(line) for line in log.read_text().splitlines()]
        return result, lines, calls

    TWO_PAGES = {"threads": {
        "": page([thread("T1", [comment(101), comment(102, login="agent-bot", body="Done.")]),
                  thread("T2", [comment(201)], resolved=True)], after="P2"),
        "P2": page([thread("T3", [comment(301)], path="README.md", line=None)]),
    }}

    def test_list_prints_each_thread_once_across_pages(self):
        result, lines, calls = self.run_helper(self.TWO_PAGES, "list", "12")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([t["thread"] for t in lines], ["T1", "T2", "T3"])
        first = lines[0]
        self.assertEqual((first["pr"], first["path"], first["line"], first["author"],
                          first["resolved"], first["reply_to"]),
                         (12, "scripts/a.py", 7, "maintainer", False, 101))
        self.assertEqual([(c["id"], c["author"], c["body"]) for c in first["comments"]],
                         [(101, "maintainer", "Please rename this."),
                          (102, "agent-bot", "Done.")])
        self.assertEqual(len(calls), 2)
        self.assertFalse([a for a in calls[0]["args"] if a.startswith("after=")])
        self.assertIn("after=P2", calls[1]["args"])
        self.assertIn("number=12", calls[0]["args"])

    def test_unresolved_filters_resolved_threads(self):
        result, lines, _ = self.run_helper(self.TWO_PAGES, "list", "12", "--unresolved")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([t["thread"] for t in lines], ["T1", "T3"])

    def test_long_threads_fetch_every_comment(self):
        scenario = {
            "threads": {"": page([thread("T1", [comment(101)], more="C2")])},
            "comments": {"T1|C2": page([comment(102), comment(103)])},
        }
        result, lines, calls = self.run_helper(scenario, "list", "12")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([c["id"] for c in lines[0]["comments"]], [101, 102, 103])
        self.assertIn("thread=T1", calls[1]["args"])

    def test_reply_posts_once_into_the_named_thread(self):
        (body := Path(tempfile.mkdtemp()) / "reply.md").write_text("Renamed in abc123.\n")
        self.addCleanup(shutil.rmtree, body.parent)
        result, lines, calls = self.run_helper(self.TWO_PAGES, "reply", "12", "102",
                                               "--body-file", str(body))
        self.assertEqual(result.returncode, 0, result.stderr)
        posts = [c for c in calls if c["args"][:2] != ["api", "graphql"]]
        self.assertEqual(len(posts), 1)
        self.assertEqual(posts[0]["args"][:4], ["api", "--method", "POST",
                                                "repos/{owner}/{repo}/pulls/12/comments/101/replies"])
        self.assertEqual(json.loads(posts[0]["stdin"]), {"body": "Renamed in abc123.\n"})
        self.assertEqual(lines, [{"pr": 12, "thread": "T1", "reply_to": 101, "id": 9001,
                                  "url": "https://github.example/r/9001"}])

    def test_reply_reads_the_body_from_stdin(self):
        result, _, calls = self.run_helper(self.TWO_PAGES, "reply", "12", "301",
                                           "--body-file", "-", stdin="Fixed.")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(calls[-1]["stdin"]), {"body": "Fixed."})
        self.assertTrue(calls[-1]["args"][3].endswith("/pulls/12/comments/301/replies"))

    def test_reply_to_a_comment_outside_the_pr_posts_nothing(self):
        result, _, calls = self.run_helper(self.TWO_PAGES, "reply", "12", "999",
                                           "--body-file", "-", stdin="Fixed.")
        self.assertEqual(result.returncode, 1)
        self.assertIn("999", result.stderr)
        self.assertTrue(all(c["args"][:2] == ["api", "graphql"] for c in calls))

    def test_an_empty_body_posts_nothing(self):
        result, _, calls = self.run_helper(self.TWO_PAGES, "reply", "12", "101",
                                           "--body-file", "-", stdin="  \n")
        self.assertEqual(result.returncode, 1)
        self.assertIn("empty", result.stderr)
        self.assertEqual(calls, [])

    def test_gh_errors_become_a_clear_message(self):
        scenario = {"fail": "GraphQL: Could not resolve to a PullRequest with the number of 99."}
        result, lines, _ = self.run_helper(scenario, "list", "99")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(lines, [])
        self.assertTrue(result.stderr.startswith("Error: `gh api graphql` failed:"))
        self.assertIn("Could not resolve", result.stderr)

    def test_no_command_resolves_edits_or_deletes(self):
        source = HELPER.read_text()
        for forbidden in ("mutation", "resolveReviewThread", "PATCH", "DELETE", "PUT"):
            with self.subTest(forbidden=forbidden):
                self.assertNotIn(forbidden, source)
        result = subprocess.run([sys.executable, str(HELPER), "resolve", "12"],
                                capture_output=True, text=True, timeout=60, check=False)
        self.assertNotEqual(result.returncode, 0)


if __name__ == "__main__":
    unittest.main()
