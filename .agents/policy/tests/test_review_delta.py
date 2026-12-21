"""Tests for scripts/review_delta.py, which measures what changed in a PR since its last review.

Each test builds a real temporary repository: a bare remote, a clone with a sprint branch, and a
ticket branch pushed to the remote. Only `gh` is faked, on PATH, to answer
`gh pr view <n> --json baseRefName,headRefOid` with the PR's base and current head.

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
from script_harness import QUIET_GIT, bare_push_target, copy_of_fixture, run_script

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "scripts" / "review_delta.py"
SPRINT = "feat/sprint-1-demo"
TICKET = "feat/ticket-1.1-thing"

FAKE_GH = textwrap.dedent('''\
    import json, os, sys
    args = sys.argv[1:]
    with open(os.environ["FAKE_GH_LOG"], "a") as f:
        f.write(json.dumps(args) + "\\n")
    pr = json.load(open(os.environ["FAKE_GH_PR"]))
    if pr is None:
        sys.exit("fake gh: HTTP 502")
    if args[:2] == ["pr", "view"]:
        print(json.dumps(pr))
    else:
        sys.exit("fake gh: unexpected call " + " ".join(args))
''')

# Forty lines of the ticket's own change, so a small fix stays well under the rewrite threshold.
LINES = "".join(f"line {n}\n" for n in range(1, 41))


class ReviewDeltaTest(unittest.TestCase):
    def setUp(self):
        # The repositories below are built once per class and copied for each test.
        self.use(copy_of_fixture(self, self.build))
        self.git("remote", "set-url", "origin", str(self.remote))
        self.reviewed = self.git("rev-parse", TICKET)

    def use(self, tmp):
        self.tmp = tmp
        self.env = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1",
                        GIT_AUTHOR_NAME="Test", GIT_AUTHOR_EMAIL="test@example.com",
                        GIT_COMMITTER_NAME="Test", GIT_COMMITTER_EMAIL="test@example.com",
                        **QUIET_GIT)
        self.env["PATH"] = f"{self.tmp / 'bin'}{os.pathsep}{self.env['PATH']}"
        self.env["FAKE_GH_LOG"] = str(self.tmp / "gh.log")
        self.env["FAKE_GH_PR"] = str(self.tmp / "pr.json")
        self.remote = self.tmp / "remote.git"
        self.repo = self.tmp / "repo"

    def build(self, tmp):
        self.use(tmp)
        (self.tmp / "bin").mkdir()
        write_python_fake(self.tmp / "bin" / "gh", FAKE_GH)

        bare_push_target(self.remote, env=self.env, branch="main")
        self.git("clone", str(self.remote), str(self.repo), cwd=self.tmp)
        self.commit("README.md", "Readme\n")
        self.commit("app.py", "def one():\n    return 1\n")
        self.git("switch", "-c", SPRINT)
        self.git("push", "-u", "origin", SPRINT)
        self.git("switch", "-c", TICKET)
        self.commit("ticket.txt", LINES)
        self.reviewed = self.commit("notes.txt", "first note\n")
        self.git("push", "-u", "origin", TICKET)

    # --- helpers -------------------------------------------------------------------------

    def git(self, *args, cwd=None):
        result = subprocess.run(["git", *args], cwd=cwd or self.repo, env=self.env,
                                capture_output=True, text=True, check=False)
        if result.returncode != 0:
            self.fail(f"git {' '.join(args)} failed: {result.stderr}")
        return result.stdout.strip()

    def commit(self, name, text):
        (self.repo / name).write_text(text)
        self.git("add", name)
        self.git("commit", "-m", f"change {name}")
        return self.git("rev-parse", "HEAD")

    def pr(self, head, base=SPRINT):
        Path(self.env["FAKE_GH_PR"]).write_text(
            json.dumps({"baseRefName": base, "headRefOid": head}))

    def push_ticket(self):
        self.git("push", "--force", "origin", TICKET)
        head = self.git("rev-parse", "HEAD")
        self.pr(head)
        return head

    def advance_sprint(self):
        """Another ticket merges into the sprint branch after the review."""
        self.git("switch", SPRINT)
        self.commit("other.txt", "another ticket\n")
        self.git("push", "origin", SPRINT)
        self.git("switch", TICKET)

    def run_delta(self, since=None, *extra):
        return run_script(SCRIPT, ["7", "--since", since or self.reviewed, *extra],
                          cwd=self.repo, env=self.env)

    def gh_calls(self):
        log = Path(self.env["FAKE_GH_LOG"])
        return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []

    # --- identical -----------------------------------------------------------------------

    def test_the_same_head_is_identical(self):
        self.pr(self.reviewed)
        result = self.run_delta()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(result.stdout.startswith("identical"), result.stdout)

    def test_a_pure_rebase_onto_a_moved_base_is_identical(self):
        self.advance_sprint()
        self.git("rebase", f"origin/{SPRINT}")
        head = self.push_ticket()
        self.assertNotEqual(head, self.reviewed)
        result = self.run_delta()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(result.stdout.startswith("identical"), result.stdout)

    # --- delta ---------------------------------------------------------------------------

    def test_a_fix_commit_is_a_delta_with_its_files_and_line_counts(self):
        self.commit("notes.txt", "first note\nsecond note\nthird note\n")
        self.push_ticket()
        result = self.run_delta()
        self.assertEqual(result.returncode, 0, result.stderr)
        first = result.stdout.splitlines()[0]
        self.assertTrue(first.startswith("delta"), result.stdout)
        self.assertIn("1 file", first)
        self.assertIn("+2 -0", first)
        self.assertIn("notes.txt +2 -0", result.stdout)
        self.assertNotIn("ticket.txt", result.stdout)
        self.assertIn(f"git diff {self.reviewed}", result.stdout)

    def test_a_fix_after_a_rebase_counts_only_the_ticket_s_own_change(self):
        self.advance_sprint()
        self.git("rebase", f"origin/{SPRINT}")
        self.commit("notes.txt", "first note, fixed\n")
        self.push_ticket()
        result = self.run_delta()
        self.assertEqual(result.returncode, 0, result.stderr)
        first = result.stdout.splitlines()[0]
        self.assertTrue(first.startswith("delta"), result.stdout)
        self.assertIn("1 file", first)
        self.assertIn("+1 -1", first)
        # The sprint's own new file is not part of the ticket's delta.
        self.assertNotIn("other.txt", result.stdout)
        self.assertIn("git range-diff", result.stdout)

    def test_a_changed_binary_file_after_a_rebase_is_a_delta(self):
        (self.repo / "logo.bin").write_bytes(b"\x00\x01old")
        self.git("add", "logo.bin")
        self.git("commit", "-m", "add logo")
        self.reviewed = self.push_ticket()
        self.advance_sprint()
        self.git("rebase", f"origin/{SPRINT}")
        (self.repo / "logo.bin").write_bytes(b"\x00\x01new")
        self.git("add", "logo.bin")
        self.git("commit", "-m", "change logo")
        self.push_ticket()
        result = self.run_delta()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(result.stdout.startswith("delta: 1 file"), result.stdout)
        self.assertIn("logo.bin +1 -1", result.stdout)

    def test_a_mode_only_change_names_the_file(self):
        self.git("update-index", "--chmod=+x", "notes.txt")
        self.git("commit", "-m", "make notes executable")
        self.push_ticket()
        result = self.run_delta()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(result.stdout.startswith("delta: 1 file"), result.stdout)
        self.assertIn("notes.txt mode 100644 -> 100755", result.stdout)

    def test_a_mode_only_change_after_a_rebase_names_the_file(self):
        self.advance_sprint()
        self.git("rebase", f"origin/{SPRINT}")
        self.git("update-index", "--chmod=+x", "notes.txt")
        self.git("commit", "-m", "make notes executable")
        self.push_ticket()
        result = self.run_delta()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(result.stdout.startswith("delta: 1 file"), result.stdout)
        self.assertIn("notes.txt mode 100644 -> 100755", result.stdout)
        self.assertNotIn("other.txt", result.stdout)

    def test_a_non_ascii_path_is_printed_readably(self):
        self.commit("café.txt", "un\ndeux\n")
        self.push_ticket()
        result = self.run_delta()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("café.txt +2 -0", result.stdout)

    def test_a_copy_outside_the_repository_runs_against_the_current_directory(self):
        copy = self.tmp / "base-copy"
        (copy / "lib").mkdir(parents=True)
        shutil.copy(SCRIPT, copy / "review_delta.py")
        for name in ("__init__.py", "patch_identity.py"):
            shutil.copy(SCRIPT.parent / "lib" / name, copy / "lib" / name)
        self.commit("notes.txt", "first note\nsecond note\n")
        self.push_ticket()
        result = subprocess.run(
            [sys.executable, str(copy / "review_delta.py"), "7", "--since", self.reviewed],
            cwd=self.repo, env=self.env, capture_output=True, text=True, timeout=60,
            check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("notes.txt +1 -0", result.stdout)

    # --- rewrite -------------------------------------------------------------------------

    def test_a_delta_over_half_of_the_pr_is_a_rewrite(self):
        self.commit("ticket.txt", LINES.replace("line", "row"))
        self.push_ticket()
        result = self.run_delta()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(result.stdout.startswith("rewrite"), result.stdout)
        self.assertIn("ticket.txt", result.stdout)

    def test_the_threshold_is_a_named_constant(self):
        text = SCRIPT.read_text(encoding="utf-8")
        self.assertRegex(text, r"(?m)^REWRITE_SHARE = 0\.5\b")

    # --- reads only, failures ------------------------------------------------------------

    def test_it_asks_gh_only_for_the_pr_view(self):
        self.pr(self.reviewed)
        self.run_delta()
        calls = self.gh_calls()
        self.assertTrue(calls)
        for call in calls:
            self.assertEqual(call[:3], ["pr", "view", "7"], call)

    def test_it_changes_no_branch_and_no_file(self):
        self.commit("notes.txt", "first note\nsecond note\n")
        head = self.push_ticket()
        before = self.git("status", "--porcelain")
        self.run_delta()
        self.assertEqual(self.git("rev-parse", "HEAD"), head)
        self.assertEqual(self.git("status", "--porcelain"), before)
        self.assertEqual(self.git("branch", "--show-current"), TICKET)

    def test_an_unknown_reviewed_head_fails(self):
        self.pr(self.reviewed)
        result = self.run_delta("0" * 40)
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("0" * 12, result.stderr)

    def test_a_gh_failure_fails(self):
        Path(self.env["FAKE_GH_PR"]).write_text("null")
        result = self.run_delta()
        self.assertEqual(result.returncode, 1)
        self.assertIn("gh pr view", result.stderr)

    def test_usage_errors_exit_2(self):
        result = subprocess.run([sys.executable, str(SCRIPT), "7"], cwd=self.repo, env=self.env,
                                capture_output=True, text=True, timeout=60, check=False)
        self.assertEqual(result.returncode, 2)

    def test_the_docstring_states_the_exit_codes(self):
        text = SCRIPT.read_text(encoding="utf-8")
        self.assertIn("Exit codes:", text)
        self.assertIn("Usage: scripts/review_delta.py <pr> --since <reviewed-head>", text)


if __name__ == "__main__":
    unittest.main()
