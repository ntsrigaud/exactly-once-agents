"""Tests for scripts/triage_issue.py, the draft of one triage proposal per issue (#589).

The `issue-triage` skill posts one `TRIAGE-PROPOSAL` comment per open issue: its category, its
duplicate candidates with a grade, the code path checked, and a proposed priority and size. The
helper only reads: it gathers the candidates and prints a draft the agent completes; it never
posts, closes, labels, or plans. A fake `gh` on PATH serves `issue view` and `issue list` from a
state file and logs every call, so a test can show that no call writes. Each test runs a copy of
the script next to its own `.agents/config.json`.

Run: python3 -m unittest discover -s .agents/policy/tests -p 'test_triage_issue.py'
"""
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
SCRIPT = REPO_ROOT / "scripts" / "triage_issue.py"
SKILL = REPO_ROOT / ".agents" / "skills" / "issue-triage" / "SKILL.md"
sys.path.insert(0, str(REPO_ROOT / ".agents" / "policy"))
import policy  # noqa: E402

REPO = "acme/app"

FAKE_GH = textwrap.dedent('''\
    import json, os, sys
    args = sys.argv[1:]
    state = json.load(open(os.environ["FAKE_GH_STATE"]))
    with open(os.environ["FAKE_GH_LOG"], "a") as f:
        f.write(json.dumps(args) + "\\n")
    if "--repo" in args and args[args.index("--repo") + 1] != state["repo"]:
        sys.exit("fake gh: wrong repository")
    fields = args[args.index("--json") + 1].split(",") if "--json" in args else []
    def pick(issue):
        return {k: issue.get(k) for k in fields}
    issues = state["issues"]
    if args[:2] == ["issue", "view"]:
        number = args[2]
        if number not in issues:
            sys.stderr.write("GraphQL: Could not resolve to an issue (" + number + ")\\n")
            sys.exit(1)
        print(json.dumps(pick(issues[number])))
        sys.exit(0)
    if args[:2] == ["issue", "list"]:
        wanted = args[args.index("--state") + 1] if "--state" in args else "open"
        found = [i for i in issues.values()
                 if wanted == "all" or i["state"].lower() == wanted]
        found.sort(key=lambda i: -i["number"])
        limit = int(args[args.index("--limit") + 1]) if "--limit" in args else 30
        print(json.dumps([pick(i) for i in found[:limit]]))
        sys.exit(0)
    sys.exit("fake gh: unexpected call " + " ".join(args))
''')


def issue(number, title, body="", state="OPEN", labels=(), comments=()):
    """An issue as gh returns it. A comment is its text, written by a collaborator, or a
    (text, authorAssociation) pair."""
    pairs = [(c, "COLLABORATOR") if isinstance(c, str) else c for c in comments]
    return {"number": number, "title": title, "body": body, "state": state,
            "url": f"https://github.com/{REPO}/issues/{number}",
            "labels": [{"name": name} for name in labels],
            "comments": [{"body": text, "authorAssociation": association,
                          "url": f"https://github.com/{REPO}/issues/{number}#c{i}"}
                         for i, (text, association) in enumerate(pairs)]}


REPORT = issue(40, "fix(scripts): agent_watch.py crashes on a closed pull request",
               "Running `scripts/agent_watch.py 12` on a closed PR raises KeyError in "
               "`scripts/agent_watch.py`. Also see `scripts/missing_tool.py`.")
SAME = issue(31, "fix(scripts): agent_watch.py crashes on a closed pull request",
             "KeyError in scripts/agent_watch.py when the PR is closed.")
NEAR = issue(25, "agent_watch.py ignores closed pull requests",
             "The watcher keeps waiting on a closed pull request.", state="CLOSED")
FAR = issue(12, "docs(readme): describe the release lanes", "The README lacks the lanes.")


class TriageIssueTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        (self.tmp / "scripts").mkdir()
        shutil.copy(SCRIPT, self.tmp / "scripts" / "triage_issue.py")
        (self.tmp / "scripts" / "agent_watch.py").write_text("print('watch')\n")
        (self.tmp / ".agents").mkdir()
        (self.tmp / ".agents" / "config.json").write_text(json.dumps({"github_repo": REPO}))
        (self.tmp / "bin").mkdir()
        write_python_fake(self.tmp / "bin" / "gh", FAKE_GH)
        self.state_file = self.tmp / "state.json"
        self.log = self.tmp / "gh.log"
        self.log.write_text("")

    def given(self, *issues):
        state = {"repo": REPO, "issues": {str(i["number"]): i for i in issues}}
        self.state_file.write_text(json.dumps(state))

    def calls(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()]

    def run_script(self, *args, in_process=True):
        env = {**os.environ, "PATH": f"{self.tmp / 'bin'}{os.pathsep}{os.environ['PATH']}",
               "FAKE_GH_STATE": str(self.state_file), "FAKE_GH_LOG": str(self.log)}
        script = self.tmp / "scripts" / "triage_issue.py"
        if in_process:
            return run_in_process(script, args, env=env, cwd=self.tmp)
        return subprocess.run([sys.executable, str(script), *args], env=env, cwd=self.tmp,
                              capture_output=True, text=True, timeout=60, check=False)

    # --- the draft -----------------------------------------------------------------------

    def test_the_draft_names_category_duplicates_code_path_priority_and_size(self):
        self.given(REPORT, SAME, NEAR, FAR)
        result = self.run_script("40", in_process=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        draft = result.stdout
        for field in ("- **Category**:", "- **Duplicate candidates**:", "- **Code path checked**:",
                      "- **Proposed priority**:", "- **Proposed size**:"):
            with self.subTest(field=field):
                self.assertIn(field, draft)
        self.assertIn("- **Category**: bug", draft)
        self.assertEqual([line for line in draft.splitlines()
                          if line.startswith("TRIAGE-PROPOSAL:")][-1], draft.splitlines()[-1])

    def test_a_likely_duplicate_is_linked_and_no_new_ticket_is_proposed(self):
        self.given(REPORT, SAME, NEAR, FAR)
        draft = self.run_script("40").stdout
        self.assertIn("Confident duplicate: #31", draft)
        self.assertTrue(draft.rstrip().endswith("TRIAGE-PROPOSAL: duplicate #31"), draft)
        self.assertNotIn("TRIAGE-PROPOSAL: ticket", draft)

    def test_candidates_are_graded_and_an_unrelated_issue_is_left_out(self):
        self.given(REPORT, SAME, NEAR, FAR)
        draft = self.run_script("40").stdout
        self.assertRegex(draft, r"(Possibly related|Weak resemblance): #25 .*\(closed\)")
        self.assertNotIn("#12", draft)

    def test_no_candidate_reads_no_match_and_leaves_the_outcome_to_fill(self):
        self.given(REPORT, FAR)
        draft = self.run_script("40").stdout
        self.assertIn("No match", draft)
        self.assertIn("TRIAGE-PROPOSAL: <fill:", draft)

    def test_a_candidate_title_cannot_mention_or_link_anyone(self):
        loud = issue(31, "fix(scripts): agent_watch.py crashes on a closed pull request "
                     "@octocat @acme/maintainers #7 `x`` y`", SAME["body"])
        self.given(REPORT, loud)
        draft = self.run_script("40").stdout
        line = next(line for line in draft.splitlines() if "#31" in line)
        outside = re.sub(r"(`+)(?!`).*?(?<!`)\1(?!`)", "", line)
        self.assertNotIn("@", outside, line)
        self.assertNotIn("#7", outside, line)
        self.assertIn("@octocat @acme/maintainers #7 `x`` y`", line)

    def test_paths_the_issue_names_are_checked_against_the_checkout(self):
        self.given(REPORT)
        draft = self.run_script("40").stdout
        self.assertIn("`scripts/agent_watch.py` (exists)", draft)
        self.assertIn("`scripts/missing_tool.py` (not in this checkout)", draft)
        self.assertIn("- **Code path checked**: <fill:", draft)

    def test_a_path_outside_the_checkout_is_never_reported(self):
        outside = self.tmp.parent / f"{self.tmp.name}-outside"
        outside.mkdir()
        self.addCleanup(shutil.rmtree, outside)
        (outside / "id_ed25519.pub").write_text("ssh-ed25519 AAAA\n")
        (self.tmp / "scripts" / "escape").symlink_to(outside, target_is_directory=True)
        (self.tmp / "scripts" / "secret.txt").symlink_to(outside / "id_ed25519.pub")
        body = (f"See `../{outside.name}/id_ed25519.pub`, `scripts/../../{outside.name}/"
                f"id_ed25519.pub`, `{outside}/id_ed25519.pub`, `/etc/ssl/openssl.cnf`, "
                "`scripts/escape/id_ed25519.pub`, `scripts/secret.txt`, and "
                "`scripts/agent_watch.py`.")
        self.given(issue(48, "fix: paths", body))
        draft = self.run_script("48").stdout
        self.assertIn("`scripts/agent_watch.py` (exists)", draft)
        listed = [line for line in draft.splitlines() if line.startswith("  - `")]
        self.assertEqual(listed, ["  - `scripts/agent_watch.py` (exists)"], draft)
        self.assertNotIn("id_ed25519", draft)
        self.assertNotIn("openssl", draft)

    def test_a_path_the_file_system_cannot_resolve_still_gets_a_draft(self):
        (self.tmp / "scripts" / "loop_a").symlink_to("loop_b")
        (self.tmp / "scripts" / "loop_b").symlink_to("loop_a")
        body = ("See `scripts/" + "a" * 300 + "/x.py`, `" + "a/" * 3000 + "x.py`, "
                "`scripts/loop_a/x.py`, and `scripts/agent_watch.py`.")
        self.given(issue(49, "fix: long", body))
        result = self.run_script("49")
        self.assertEqual(result.returncode, 0, result.stderr)
        listed = [line for line in result.stdout.splitlines() if line.startswith("  - `")]
        self.assertEqual(listed, ["  - `scripts/agent_watch.py` (exists)"], result.stdout)

    def test_a_branch_name_with_a_version_is_not_taken_for_a_path(self):
        self.given(issue(47, "fix: z", "Seen on `test/ticket-38.4` and `fix/ticket-9.1-x`."))
        self.assertNotIn("not in this checkout", self.run_script("47").stdout)

    def test_the_category_comes_from_a_label_when_the_title_has_no_type(self):
        self.given(issue(41, "Add a dark theme", labels=("enhancement",)))
        self.assertIn("- **Category**: feature", self.run_script("41").stdout)
        self.given(issue(42, "Something odd happens"))
        self.assertIn("- **Category**: <fill:", self.run_script("42").stdout)

    def test_the_helper_only_reads(self):
        self.given(REPORT, SAME)
        self.run_script("40")
        self.assertTrue(self.calls())
        for call in self.calls():
            with self.subTest(call=call):
                self.assertIn(call[:2], (["issue", "view"], ["issue", "list"]))
                self.assertEqual(call[call.index("--repo") + 1], REPO)

    # --- one proposal per issue ------------------------------------------------------------

    def test_an_issue_with_a_proposal_is_refused_and_the_comment_named(self):
        done = issue(43, "fix: x", comments=("Looks fine.\n\nTRIAGE-PROPOSAL: ticket",))
        self.given(done)
        result = self.run_script("43")
        self.assertEqual(result.returncode, 3)
        self.assertIn("#c0", result.stderr)
        self.assertEqual(result.stdout, "")

    def test_only_a_proposal_by_the_owner_a_member_or_a_collaborator_counts(self):
        for association in ("OWNER", "MEMBER", "COLLABORATOR"):
            with self.subTest(association=association):
                self.given(issue(43, "fix: x", comments=(("TRIAGE-PROPOSAL: ticket",
                                                          association),)))
                self.assertEqual(self.run_script("43").returncode, 3)
                self.assertEqual(self.run_script("--pending").stdout, "")
        for association in ("NONE", "CONTRIBUTOR", "FIRST_TIME_CONTRIBUTOR", "FIRST_TIMER",
                            "MANNEQUIN", None):
            with self.subTest(association=association):
                self.given(issue(43, "fix: x", comments=(("TRIAGE-PROPOSAL: no-ticket",
                                                          association),)))
                result = self.run_script("43")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("## Triage proposal for #43", result.stdout)
                self.assertEqual(self.run_script("--pending").stdout, "#43 fix: x\n")

    def test_a_closed_issue_is_refused(self):
        self.given(issue(44, "fix: y", state="CLOSED"))
        result = self.run_script("44")
        self.assertEqual(result.returncode, 1)
        self.assertIn("not open", result.stderr)

    def test_a_missing_issue_fails_with_the_gh_error(self):
        self.given(REPORT)
        result = self.run_script("99")
        self.assertEqual(result.returncode, 1)
        self.assertIn("Could not resolve", result.stderr)

    def test_pending_lists_open_reports_without_a_proposal(self):
        ticket = issue(45, "feat: z", "**Ticket branch**: `feat/ticket-9.1-z`\n")
        sprint = issue(46, "Sprint 9", "**Sprint branch**: `feat/sprint-9-x`\n")
        done = issue(43, "fix: x", comments=("TRIAGE-PROPOSAL: no-ticket",))
        self.given(REPORT, NEAR, ticket, sprint, done)
        result = self.run_script("--pending")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([line.split()[0] for line in result.stdout.splitlines()], ["#40"])

    # --- the filled draft ------------------------------------------------------------------

    def filled(self, outcome="ticket", **replace):
        lines = {"Category": "bug", "Duplicate candidates": "No match",
                 "Code path checked": "`scripts/agent_watch.py:88` reads `pr['state']`",
                 "Proposed priority": "high", "Proposed size": "1"}
        lines.update(replace)
        body = "".join(f"- **{key}**: {value}\n" for key, value in lines.items())
        path = self.tmp / "draft.md"
        path.write_text(f"## Triage proposal\n\n{body}\nTRIAGE-PROPOSAL: {outcome}\n")
        return path

    def test_check_accepts_a_complete_draft(self):
        for outcome in ("ticket", "no-ticket", "needs-info", "duplicate #31"):
            with self.subTest(outcome=outcome):
                result = self.run_script("--check", str(self.filled(outcome)))
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.calls(), [])

    def test_check_refuses_a_placeholder_a_missing_field_or_a_bad_outcome(self):
        cases = {"placeholder": self.filled(**{"Proposed size": "<fill: 1-5 phases>"}),
                 "outcome": self.filled("maybe"),
                 "duplicate": self.filled("duplicate"),
                 "missing": self.filled()}
        cases["missing"].write_text(cases["missing"].read_text().replace("- **Category**: bug\n",
                                                                         ""))
        for name, path in cases.items():
            with self.subTest(case=name):
                result = self.run_script("--check", str(path))
                self.assertEqual(result.returncode, 1, name)

    def test_check_accepts_the_helpers_own_draft_with_several_candidates(self):
        self.given(REPORT, SAME, NEAR, FAR)
        result = self.run_script("40")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("- **Duplicate candidates**:\n  - ", result.stdout)
        self.assertGreaterEqual(len(re.findall(r"^  - [^`]*: #\d+ ", result.stdout, re.M)), 2,
                                result.stdout)
        text = re.sub(r"<fill:[^>]*>", "`scripts/agent_watch.py:88` reads `pr['state']`",
                      result.stdout)
        path = self.tmp / "draft.md"
        path.write_text(text)
        result = self.run_script("--check", str(path))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("complete", result.stdout)

    def test_check_refuses_a_candidate_heading_with_nothing_nested(self):
        heading = "- **Duplicate candidates**: No match\n"
        for name, empty in (("next field", "- **Duplicate candidates**:\n"),
                            ("blank line", "- **Duplicate candidates**:\n  \n"),
                            ("trailing space", "- **Duplicate candidates**: \n")):
            with self.subTest(case=name):
                path = self.filled()
                path.write_text(path.read_text().replace(heading, empty))
                result = self.run_script("--check", str(path))
                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn("missing field: Duplicate candidates", result.stdout)


class SkillTest(unittest.TestCase):
    def test_the_documented_posting_form_is_allowed_and_closing_is_gated(self):
        text = SKILL.read_text()
        post = "gh issue comment <n> --body-file docs/drafts/triage/issue_<n>.md"
        self.assertIn(post, text)
        concrete = post.replace("<n>", "40")
        self.assertEqual(policy.evaluate(concrete, project=None).action, "allow")
        self.assertEqual(policy.evaluate("gh issue close 40", project=None).action, "ask")

    def test_no_step_closes_labels_or_reprioritises(self):
        text = SKILL.read_text()
        for command in ("gh issue close", "gh issue edit", "gh issue delete", "gh issue transfer",
                        "gh project item-edit", "--add-label"):
            with self.subTest(command=command):
                self.assertNotIn(command, text)
        self.assertIn("Prefer no ticket over a guessed or duplicate ticket", text)


if __name__ == "__main__":
    unittest.main()
