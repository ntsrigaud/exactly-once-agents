"""Tests for scripts/rebase_ticket.py, which rebases a ticket branch onto its sprint branch.

Each test builds a real temporary repository: a bare remote, a clone, a sprint branch, and a
ticket branch pushed to the remote. Only `gh` is faked, on PATH, to answer
`gh api repos/{owner}/{repo}/rules/branches/<branch>` and, for a revived ticket (#461), the
sprint issues and their sub-issues. Each run reads a config of its own (`--config`), empty
unless a test sets one.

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
from script_harness import QUIET_GIT, bare_push_target, copy_of_fixture, run_script
from skill_text import skill_text
from tiers import slow

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = REPO_ROOT / "scripts"
REBASER = SCRIPTS / "rebase_ticket.py"
SPRINT = "feat/sprint-1-demo"
TICKET = "feat/ticket-1.1-thing"

FAKE_GH = textwrap.dedent('''\
    import json, os, re, sys
    args = sys.argv[1:]
    with open(os.environ["FAKE_GH_LOG"], "a") as f:
        f.write(json.dumps(args) + "\\n")
    rules = json.load(open(os.environ["FAKE_GH_RULES"]))
    # {"sprints": [issue, ...], "subs": {"<sprint number>": [issue, ...]}, "fail_subs": bool,
    # "paged": bool}, or null for a gh that cannot read issues.
    issues = json.load(open(os.environ["FAKE_GH_ISSUES"]))
    if rules is None:
        sys.exit("fake gh: HTTP 502")
    paths = [a for a in args if a.startswith("repos/")]
    subs = [m.group(1) for a in paths for m in [re.search(r"/issues/(\\d+)/sub_issues", a)] if m]
    if args[:1] == ["api"] and any("/rules/branches/" in a for a in args):
        print(json.dumps(rules))
    elif args[:1] == ["api"] and subs:
        if issues is None or issues.get("fail_subs"):
            sys.exit("fake gh: HTTP 502")
        items = issues["subs"].get(subs[0], [])
        if issues.get("paged"):
            # gh api --paginate prints each page's array back to back: one item per page here.
            sys.stdout.write("".join(json.dumps([item]) for item in items) or "[]")
        else:
            print(json.dumps(items))
    elif args[:1] == ["api"] and any("/issues?" in a and "labels=sprint" in a for a in paths):
        if issues is None:
            sys.exit("fake gh: HTTP 502")
        print(json.dumps(issues["sprints"]))
    elif args[:2] == ["pr", "list"] and os.path.exists(os.environ["FAKE_GH_PRS"]):
        # The open PRs of the head (#1848): a list, or null for a gh that cannot read them.
        prs = json.load(open(os.environ["FAKE_GH_PRS"]))
        if prs is None:
            sys.exit("fake gh: HTTP 502")
        print(json.dumps(prs))
    else:
        sys.exit("fake gh: unexpected call " + " ".join(args))
''')

# On the remote: records every ref a push updates, so a test sees what was pushed.
PRE_RECEIVE = textwrap.dedent('''\
    #!/bin/sh
    while read old new ref; do
      echo "$ref" >> "$PUSHED_REFS"
    done
''')


def load(name, path):
    sys.path.insert(0, str(SCRIPTS))
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class RebaseTicketTest(unittest.TestCase):
    def setUp(self):
        # The repositories below are built once per class and copied for each test.
        self.use(copy_of_fixture(self, self.build))
        self.git("remote", "set-url", "origin", str(self.remote))

    def use(self, tmp):
        self.tmp = tmp
        self.env = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1",
                        GIT_AUTHOR_NAME="Test", GIT_AUTHOR_EMAIL="test@example.com",
                        GIT_COMMITTER_NAME="Test", GIT_COMMITTER_EMAIL="test@example.com",
                        # GIT_EDITOR outranks `-c core.editor`: a launched role's
                        # GIT_EDITOR=false would fail every `rebase --continue` (#1094).
                        GIT_EDITOR="true", **QUIET_GIT)
        self.env["PATH"] = f"{self.tmp / 'bin'}{os.pathsep}{self.env['PATH']}"
        self.env["FAKE_GH_LOG"] = str(self.tmp / "gh.log")
        self.env["FAKE_GH_RULES"] = str(self.tmp / "rules.json")
        self.env["FAKE_GH_ISSUES"] = str(self.tmp / "issues.json")
        self.env["FAKE_GH_PRS"] = str(self.tmp / "prs.json")
        self.env["PUSHED_REFS"] = str(self.tmp / "pushed.txt")
        self.config_path = self.tmp / "config.json"
        self.remote = self.tmp / "remote.git"
        self.repo = self.tmp / "repo"

    def build(self, tmp):
        self.use(tmp)
        (self.tmp / "bin").mkdir()
        write_python_fake(self.tmp / "bin" / "gh", FAKE_GH)
        self.rules([])
        self.issues()
        self.config()

        bare_push_target(self.remote, env=self.env, branch="main")
        hook = self.remote / "hooks" / "pre-receive"
        hook.write_text(PRE_RECEIVE)
        hook.chmod(0o755)
        self.git("clone", str(self.remote), str(self.repo), cwd=self.tmp)
        self.commit("README.md", "Readme\n")
        self.git("push", "origin", "main")
        self.git("switch", "-c", "dev")
        self.git("push", "-u", "origin", "dev")
        self.git("switch", "-c", SPRINT)
        self.git("push", "-u", "origin", SPRINT)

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

    def rules(self, rules):
        Path(self.env["FAKE_GH_RULES"]).write_text(json.dumps(rules))

    def issues(self, sprints=(), subs=None, unreadable=False, fail_subs=False, paged=False):
        """What the fake gh answers for the sprint issues and their sub-issues."""
        data = None if unreadable else {"sprints": list(sprints), "subs": subs or {},
                                        "fail_subs": fail_subs, "paged": paged}
        Path(self.env["FAKE_GH_ISSUES"]).write_text(json.dumps(data))

    def config(self, **settings):
        self.config_path.write_text(json.dumps(settings))

    def prs(self, prs):
        """What the fake gh answers for `gh pr list`: a list of PRs, or None for a failure.
        Until a test sets it, the call is unexpected and the fake gh fails it."""
        Path(self.env["FAKE_GH_PRS"]).write_text(json.dumps(prs))

    def ticket(self, branch=TICKET, name="ticket.txt", text="ticket\n", start=SPRINT):
        """A ticket branch with one commit, pushed; the sprint branch then moves on."""
        self.git("switch", "-c", branch, start)
        tip = self.commit(name, text)
        self.git("push", "-u", "origin", branch)
        self.git("switch", start)
        return tip

    def advance_sprint(self, name="sprint.txt", text="sprint\n", sprint=SPRINT):
        self.git("switch", sprint)
        tip = self.commit(name, text)
        self.git("push", "origin", sprint)
        return tip

    def remote_refs(self):
        listing = self.git("for-each-ref", "--format=%(refname) %(objectname)", cwd=self.remote)
        return dict(line.split(" ") for line in listing.splitlines())

    def pushed(self):
        path = Path(self.env["PUSHED_REFS"])
        return path.read_text().split() if path.exists() else []

    def gh_calls(self):
        path = Path(self.env["FAKE_GH_LOG"])
        return [json.loads(c) for c in path.read_text().splitlines()] if path.exists() else []

    def rebase(self, *args, cwd=None, in_process=True):
        """Run the script; in process (script_harness) unless `in_process` is False."""
        Path(self.env["PUSHED_REFS"]).unlink(missing_ok=True)
        args = (*args, "--config", str(self.config_path))
        if in_process:
            return run_script(REBASER, args, cwd=cwd or self.repo, env=self.env)
        return subprocess.run([sys.executable, str(REBASER), *args], cwd=cwd or self.repo,
                              env=self.env, capture_output=True, text=True, check=False)

    def is_ancestor(self, commit, ref, cwd=None):
        return subprocess.run(["git", "merge-base", "--is-ancestor", commit, ref],
                              cwd=cwd or self.repo, env=self.env, check=False).returncode == 0

    # --- acceptance criteria -------------------------------------------------------------

    def test_ticket_branch_is_rebased_and_pushed_with_a_lease(self):
        old = self.ticket()
        sprint_tip = self.advance_sprint()

        result = self.rebase(TICKET, in_process=False)  # a real interpreter, end to end

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        new = self.remote_refs()[f"refs/heads/{TICKET}"]
        self.assertNotEqual(new, old)
        self.assertTrue(self.is_ancestor(sprint_tip, new, cwd=self.remote))
        self.assertEqual(self.git("rev-parse", TICKET), new)
        self.assertIn(f"--force-with-lease={TICKET}:{old}", result.stdout)
        self.assertEqual(self.pushed(), [f"refs/heads/{TICKET}"])
        # The checkout it ran from is where it was.
        self.assertEqual(self.git("branch", "--show-current"), SPRINT)

    def test_a_checkout_on_another_branch_never_switches_to_the_ticket(self):
        # The Lead's checkout stays on the sprint branch even with a current local ticket
        # branch: the rebase runs in a temporary worktree, and the local ref follows (#963).
        old = self.ticket()
        sprint_tip = self.advance_sprint()
        moves = self.git("reflog", "--format=%H", "HEAD").splitlines()
        worktrees = self.git("worktree", "list", "--porcelain")

        result = self.rebase(TICKET)

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        # HEAD never moved: no switch to the ticket branch and back.
        self.assertEqual(self.git("reflog", "--format=%H", "HEAD").splitlines(), moves)
        self.assertEqual(self.git("branch", "--show-current"), SPRINT)
        new = self.remote_refs()[f"refs/heads/{TICKET}"]
        self.assertNotEqual(new, old)
        self.assertTrue(self.is_ancestor(sprint_tip, new, cwd=self.remote))
        self.assertEqual(self.git("rev-parse", TICKET), new)
        self.assertIn(f"--force-with-lease={TICKET}:{old}", result.stdout)
        self.assertIn("temporary worktree", result.stdout)
        self.assertEqual(self.git("worktree", "list", "--porcelain"), worktrees)

    def test_rebase_in_the_ticket_worktree(self):
        self.ticket()
        sprint_tip = self.advance_sprint()
        worktree = self.tmp / "ticket-worktree"
        self.git("worktree", "add", str(worktree), TICKET)

        result = self.rebase(TICKET, cwd=worktree)

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(self.is_ancestor(sprint_tip, self.remote_refs()[f"refs/heads/{TICKET}"],
                                         cwd=self.remote))
        self.assertEqual(self.git("branch", "--show-current", cwd=worktree), TICKET)

    def test_branch_held_by_another_worktree_is_rebased_in_a_temporary_one(self):
        old = self.ticket()
        sprint_tip = self.advance_sprint()
        held = self.tmp / "held-worktree"
        self.git("worktree", "add", str(held), TICKET)
        (held / "scratch.txt").write_text("uncommitted\n")
        before = self.git("worktree", "list", "--porcelain")

        result = self.rebase(TICKET)

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        new = self.remote_refs()[f"refs/heads/{TICKET}"]
        self.assertNotEqual(new, old)
        self.assertTrue(self.is_ancestor(sprint_tip, new, cwd=self.remote))
        self.assertIn(f"--force-with-lease={TICKET}:{old}", result.stdout)
        self.assertEqual(self.pushed(), [f"refs/heads/{TICKET}"])
        # The other worktree is untouched, and the temporary one is gone.
        self.assertEqual(self.git("rev-parse", "HEAD", cwd=held), old)
        self.assertEqual(self.git("branch", "--show-current", cwd=held), TICKET)
        self.assertEqual((held / "scratch.txt").read_text(), "uncommitted\n")
        self.assertEqual(self.git("worktree", "list", "--porcelain"), before)
        self.assertEqual(self.git("branch", "--show-current"), SPRINT)

    def test_conflict_in_the_temporary_worktree_leaves_everything_unchanged(self):
        old = self.ticket(name="same.txt", text="ticket\n")
        self.advance_sprint(name="same.txt", text="sprint\n")
        held = self.tmp / "held-worktree"
        self.git("worktree", "add", str(held), TICKET)
        before = self.git("worktree", "list", "--porcelain")

        result = self.rebase(TICKET)

        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
        self.assertIn("same.txt", result.stderr)
        self.assertEqual(self.remote_refs()[f"refs/heads/{TICKET}"], old)
        self.assertEqual(self.git("worktree", "list", "--porcelain"), before)

    def test_cleanup_failure_after_a_conflict_keeps_the_conflict(self):
        old = self.ticket(name="same.txt", text="ticket\n")
        self.advance_sprint(name="same.txt", text="sprint\n")
        held = self.tmp / "held-worktree"
        self.git("worktree", "add", str(held), TICKET)
        # A git on PATH that fails to remove a worktree and runs the real git otherwise.
        fake = self.tmp / "failing-git"
        fake.mkdir()
        (fake / "git").write_text(textwrap.dedent(f'''\
            #!/bin/sh
            if [ "$1" = worktree ] && [ "$2" = remove ]; then
              echo "fatal: simulated removal failure" >&2
              exit 1
            fi
            exec "{shutil.which("git")}" "$@"
        '''))
        (fake / "git").chmod(0o755)
        self.env["PATH"] = f"{fake}{os.pathsep}{self.env['PATH']}"

        result = self.rebase(TICKET)

        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
        self.assertIn("conflict in same.txt", result.stderr)
        self.assertIn("Warning:", result.stderr)
        self.assertIn("simulated removal failure", result.stderr)
        self.assertEqual(self.remote_refs()[f"refs/heads/{TICKET}"], old)

    def fake_git(self, script):
        """Put a git on PATH that runs `script` (sh), with `$REAL_GIT` the real git."""
        fake = self.tmp / "fake-git"
        fake.mkdir()
        (fake / "git").write_text(f'#!/bin/sh\nREAL_GIT="{shutil.which("git")}"\n' + script)
        (fake / "git").chmod(0o755)
        return fake

    def test_cleanup_failure_after_a_successful_held_rebase_pushes_nothing(self):
        old = self.ticket()
        self.advance_sprint()
        held = self.tmp / "held-worktree"
        self.git("worktree", "add", str(held), TICKET)
        fake = self.fake_git(textwrap.dedent('''\
            if [ "$1" = worktree ] && [ "$2" = remove ]; then
              echo "fatal: simulated removal failure" >&2
              exit 1
            fi
            exec "$REAL_GIT" "$@"
        '''))
        self.env["PATH"] = f"{fake}{os.pathsep}{self.env['PATH']}"

        result = self.rebase(TICKET)

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("could not be removed", result.stderr)
        self.assertIn("simulated removal failure", result.stderr)
        self.assertNotIn("Pushing:", result.stdout)
        self.assertEqual(self.pushed(), [])
        self.assertEqual(self.remote_refs()[f"refs/heads/{TICKET}"], old)

    def git_vanishing_after_rebase_abort(self):
        """A PATH whose only git disappears once `git rebase --abort` has run.

        Every later git call then fails with an OS error: git cannot run at all.
        """
        fake = self.fake_git(textwrap.dedent(f'''\
            "$REAL_GIT" "$@"
            status=$?
            if [ "$1" = rebase ] && [ "$2" = --abort ]; then
              "{shutil.which("rm")}" -f "$0"
            fi
            exit $status
        '''))
        # Real git must not be reachable through PATH, so the fake names rm by its full path;
        # the fake gh names its interpreter by its full path too.
        path = self.env["PATH"]
        self.env["PATH"] = f"{fake}{os.pathsep}{self.tmp / 'bin'}"
        return path

    def test_cleanup_that_cannot_run_git_after_a_conflict_keeps_the_conflict(self):
        old = self.ticket(name="same.txt", text="ticket\n")
        self.advance_sprint(name="same.txt", text="sprint\n")
        held = self.tmp / "held-worktree"
        self.git("worktree", "add", str(held), TICKET)
        path = self.git_vanishing_after_rebase_abort()

        result = self.rebase(TICKET)
        self.env["PATH"] = path  # for the test's own git calls below

        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
        self.assertIn("conflict in same.txt", result.stderr)
        self.assertIn("Warning:", result.stderr)
        self.assertIn("could not run", result.stderr)
        self.assertEqual(self.remote_refs()[f"refs/heads/{TICKET}"], old)

    def test_restore_that_cannot_run_git_after_a_conflict_keeps_the_conflict(self):
        old = self.ticket(name="same.txt", text="ticket\n")
        self.advance_sprint(name="same.txt", text="sprint\n")
        path = self.git_vanishing_after_rebase_abort()

        result = self.rebase(TICKET)
        self.env["PATH"] = path  # for the test's own git calls below

        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
        self.assertIn("conflict in same.txt", result.stderr)
        self.assertIn("Warning:", result.stderr)
        self.assertIn("could not run", result.stderr)
        self.assertEqual(self.remote_refs()[f"refs/heads/{TICKET}"], old)

    def test_onto_accepts_the_remote_tracking_name(self):
        self.ticket()
        sprint_tip = self.advance_sprint()

        result = self.rebase(TICKET, "--onto", f"origin/{SPRINT}")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(self.is_ancestor(sprint_tip, self.remote_refs()[f"refs/heads/{TICKET}"],
                                         cwd=self.remote))

    def test_lease_refuses_a_branch_that_moved_after_the_fetch(self):
        self.ticket()
        self.advance_sprint()
        # Someone pushes to the ticket branch while the script runs: right before its push.
        other = self.tmp / "other"
        self.git("clone", "-b", TICKET, str(self.remote), str(other), cwd=self.tmp)
        self.commit("other.txt", "other\n", cwd=other)
        hook = self.repo / ".git" / "hooks" / "pre-push"
        hook.write_text(f"#!/bin/sh\ngit -C '{other}' push -q origin HEAD:{TICKET}\n")
        hook.chmod(0o755)
        theirs = self.git("rev-parse", "HEAD", cwd=other)

        result = self.rebase(TICKET)

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(self.remote_refs()[f"refs/heads/{TICKET}"], theirs)

    def test_remote_commits_missing_locally_are_never_overwritten(self):
        # The local branch has a commit the remote lacks, and the remote one the local lacks:
        # neither tip holds everything, so it refuses.
        self.ticket()
        other = self.tmp / "other"
        self.git("clone", "-b", TICKET, str(self.remote), str(other), cwd=self.tmp)
        theirs = self.commit("other.txt", "other\n", cwd=other)
        self.git("push", "origin", TICKET, cwd=other)
        self.git("switch", TICKET)
        self.commit("local.txt", "local\n")
        self.git("switch", SPRINT)
        self.advance_sprint()

        result = self.rebase(TICKET)

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(f"origin/{TICKET}", result.stderr)
        self.assertEqual(self.remote_refs()[f"refs/heads/{TICKET}"], theirs)

    def test_long_lived_and_other_branches_are_refused(self):
        self.ticket()
        before = self.remote_refs()
        for branch in ("main", "dev", SPRINT, "feat/sprint-1a-next", "proto/demo",
                       "docs/sprint-1-changelog", "worktree-agent-abc", "experiment",
                       "feat/ticket-1-no-number"):
            with self.subTest(branch=branch):
                result = self.rebase(branch)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn("not a ticket branch", result.stderr)
        self.assertEqual(self.remote_refs(), before)
        self.assertEqual(self.gh_calls(), [])

    def test_hotfix_lane_branches_are_refused_with_the_lane(self):
        # template ADR 0043: a hotfix branch is cut from a release tag and merges into main.
        self.ticket()
        before = self.remote_refs()
        for branch, reason in (("hotfix/0.22.1-notes-link", "is a hotfix branch"),
                               ("chore/hotfix-0.22.1-into-dev", "is a hotfix back-merge branch")):
            with self.subTest(branch=branch):
                result = self.rebase(branch)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn(reason, result.stderr)
                self.assertIn("never rebased onto a sprint branch", result.stderr)
                self.assertIn("template ADR 0043", result.stderr)
                result = self.rebase(branch, "--resolved", "0" * 40)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn(reason, result.stderr)
        self.assertEqual(self.remote_refs(), before)
        self.assertEqual(self.gh_calls(), [])

    def test_onto_must_be_a_sprint_branch(self):
        self.ticket()
        before = self.remote_refs()
        for onto in ("dev", "main", "feat/sprint-9-missing"):
            with self.subTest(onto=onto):
                result = self.rebase(TICKET, "--onto", onto)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(self.remote_refs(), before)

    def test_sprint_branch_comes_from_the_ticket_id(self):
        self.git("switch", "-c", "feat/sprint-12-later")
        self.git("push", "-u", "origin", "feat/sprint-12-later")
        self.ticket("fix/ticket-12.3-bug", start="feat/sprint-12-later")
        tip = self.advance_sprint(sprint="feat/sprint-12-later")
        self.advance_sprint(name="one.txt")  # Sprint 1 moves too; 12.3 must not land on it.

        result = self.rebase("fix/ticket-12.3-bug")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        new = self.remote_refs()["refs/heads/fix/ticket-12.3-bug"]
        self.assertTrue(self.is_ancestor(tip, new, cwd=self.remote))
        self.assertFalse(self.is_ancestor(self.remote_refs()[f"refs/heads/{SPRINT}"], new,
                                          cwd=self.remote))

    def test_a_split_ticket_rebases_onto_its_sprint(self):
        # A ticket split by the size cap continues its number: 12.3, then 12.3b (#487).
        self.git("switch", "-c", "feat/sprint-12-later")
        self.git("push", "-u", "origin", "feat/sprint-12-later")
        self.ticket("fix/ticket-12.3b-bug", start="feat/sprint-12-later")
        tip = self.advance_sprint(sprint="feat/sprint-12-later")

        result = self.rebase("fix/ticket-12.3b-bug")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        new = self.remote_refs()["refs/heads/fix/ticket-12.3b-bug"]
        self.assertTrue(self.is_ancestor(tip, new, cwd=self.remote))

    def test_no_matching_sprint_branch_is_refused(self):
        self.ticket("feat/ticket-2.1-orphan")
        before = self.remote_refs()

        result = self.rebase("feat/ticket-2.1-orphan")

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("feat/sprint-2-", result.stderr)
        self.assertEqual(self.remote_refs(), before)

    def test_several_matching_sprint_branches_are_refused_unless_onto_names_one(self):
        self.ticket()
        self.git("switch", "-c", "feat/sprint-1-other", SPRINT)
        other_tip = self.commit("other.txt", "other\n")
        self.git("push", "-u", "origin", "feat/sprint-1-other")
        self.git("switch", SPRINT)

        result = self.rebase(TICKET)

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("feat/sprint-1-other", result.stderr)
        self.assertIn("--onto", result.stderr)

        result = self.rebase(TICKET, "--onto", "feat/sprint-1-other")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(self.is_ancestor(other_tip, self.remote_refs()[f"refs/heads/{TICKET}"],
                                         cwd=self.remote))

    def test_onto_a_sprint_branch_of_another_sprint_is_refused(self):
        old = self.ticket()
        self.git("switch", "-c", "feat/sprint-2-other", SPRINT)
        self.commit("other.txt", "other\n")
        self.git("push", "-u", "origin", "feat/sprint-2-other")
        self.git("switch", SPRINT)
        before = self.remote_refs()

        result = self.rebase(TICKET, "--onto", "feat/sprint-2-other")

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("feat/sprint-2-other", result.stderr)
        self.assertIn("feat/sprint-1-", result.stderr)
        self.assertEqual(self.remote_refs(), before)
        self.assertEqual(self.git("rev-parse", TICKET), old)
        # It looks for a revived ticket (#461), and refuses before reading any branch rules.
        self.assertEqual([call for call in self.gh_calls() if "/rules/" in " ".join(call)], [])

    def test_update_refs_config_never_moves_other_local_branches(self):
        self.git("config", "rebase.updateRefs", "true")
        self.git("switch", "-c", TICKET, SPRINT)
        first = self.commit("one.txt", "one\n")
        self.commit("two.txt", "two\n")
        self.git("push", "-u", "origin", TICKET)
        # Another local branch points into the ticket's history.
        self.git("branch", "experiment", first)
        self.git("switch", SPRINT)
        sprint_tip = self.advance_sprint()

        result = self.rebase(TICKET)

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(self.is_ancestor(sprint_tip, self.git("rev-parse", TICKET)))
        self.assertEqual(self.git("rev-parse", "experiment"), first)
        self.assertEqual(self.pushed(), [f"refs/heads/{TICKET}"])

    def test_conflict_aborts_and_leaves_the_branch_unchanged(self):
        old = self.ticket(name="README.md", text="Ticket readme\n")
        self.advance_sprint(name="README.md", text="Sprint readme\n")
        before = self.remote_refs()

        result = self.rebase(TICKET)

        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
        self.assertIn("README.md", result.stderr)
        self.assertEqual(self.git("rev-parse", TICKET), old)
        self.assertEqual(self.remote_refs(), before)
        self.assertEqual(self.git("branch", "--show-current"), SPRINT)
        self.assertEqual(self.git("status", "--porcelain"), "")
        git_dir = Path(self.git("rev-parse", "--absolute-git-dir"))
        self.assertFalse((git_dir / "rebase-merge").exists())
        self.assertFalse((git_dir / "rebase-apply").exists())

    def test_up_to_date_branch_is_not_pushed(self):
        old = self.ticket()

        result = self.rebase(TICKET)

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.remote_refs()[f"refs/heads/{TICKET}"], old)
        self.assertEqual(self.pushed(), [])

    # --- the Lead's conflict-free rebase (#963) ------------------------------------------

    def test_a_conflict_free_rebase_reports_an_identical_patch(self):
        # AC1: the Lead runs it from its own checkout, with no local ticket branch.
        old = self.ticket()
        self.git("branch", "-D", TICKET)
        sprint_tip = self.advance_sprint()

        result = self.rebase(TICKET)

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        new = self.remote_refs()[f"refs/heads/{TICKET}"]
        self.assertTrue(self.is_ancestor(sprint_tip, new, cwd=self.remote))
        self.assertEqual(self.pushed(), [f"refs/heads/{TICKET}"])
        self.assertIn(f"Patch: identical to origin/{TICKET} at {old[:12]}", result.stdout)
        self.assertIn("git patch-id --verbatim", result.stdout)
        self.assertNotIn("rebase-ticket-", self.git("worktree", "list", "--porcelain"))
        self.assertEqual(self.git("branch", "--list", TICKET), "")
        self.assertEqual(self.git("branch", "--show-current"), SPRINT)

    def test_a_rebase_that_changes_the_context_reports_a_changed_patch(self):
        # A clean rebase can still change the patch: the sprint moved a context line.
        self.advance_sprint(name="shared.txt", text="a\nb\nc\nd\ne\nf\n")
        old = self.ticket(name="shared.txt", text="a\nb\nc\nd\nE\nf\n")
        self.git("branch", "-D", TICKET)
        self.advance_sprint(name="shared.txt", text="a\nB\nc\nd\ne\nf\n")

        result = self.rebase(TICKET)

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(f"Patch: changed from origin/{TICKET} at {old[:12]}", result.stdout)
        self.assertNotIn("Patch: identical", result.stdout)

    def test_a_ticket_without_a_diff_reports_an_empty_patch(self):
        # No change before or after the rebase: nothing to compare, and never identical.
        self.git("switch", "-c", TICKET, SPRINT)
        self.git("commit", "--allow-empty", "-m", "chore(thing): nothing yet")
        old = self.git("rev-parse", "HEAD")
        self.git("push", "-u", "origin", TICKET)
        self.git("switch", SPRINT)
        self.git("branch", "-D", TICKET)
        self.advance_sprint()

        result = self.rebase(TICKET)

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(f"Patch: empty against origin/{SPRINT}", result.stdout)
        self.assertIn(f"origin/{TICKET} at {old[:12]}", result.stdout)
        self.assertNotIn("Patch: identical", result.stdout)
        self.assertNotIn("Patch: changed", result.stdout)

    # --- the PR body's red commits after a rebase (#1848) --------------------------------

    PR_LIST = ["pr", "list", "--head", TICKET, "--state", "open", "--json", "number,body"]

    @staticmethod
    def evidence(*rows):
        """A PR body whose evidence block holds `rows`."""
        return ("## Context & Motivation\n- **Goal / Problem**: A thing.\n\n"
                "## Verification & Empirical Evidence\n"
                "| Criterion | Test | Red commit | Command |\n|---|---|---|---|\n"
                + "".join(f"{row}\n" for row in rows) + "\n## Changelog\nNone\n")

    def two_commit_ticket(self, red_text="red\n"):
        """A pushed ticket of a red commit and a green one, with no local branch; the sprint
        branch then moves on. An empty `red_text` makes the red commit empty."""
        self.git("switch", "-c", TICKET, SPRINT)
        if red_text:
            red = self.commit("test.txt", red_text)
        else:
            self.git("commit", "--allow-empty", "-m", "test(thing): nothing yet")
            red = self.git("rev-parse", "HEAD")
        green = self.commit("impl.txt", "green\n")
        self.git("push", "-u", "origin", TICKET)
        self.git("switch", SPRINT)
        self.git("branch", "-D", TICKET)
        self.advance_sprint()
        return red, green

    def red_lines(self, result):
        """The lines about the body's red commits, which follow the `Patch:` line."""
        lines = result.stdout.splitlines()
        patch = next(i for i, line in enumerate(lines) if line.startswith("Patch:"))
        self.assertEqual([line for line in lines[:patch] if line.startswith("Red commit")], [])
        return [line for line in lines[patch:] if line.startswith("Red commit")]

    def test_a_rebase_prints_the_new_commit_of_each_stale_red_commit(self):
        # AC3: one line per evidence row whose red commit left the branch, with the new
        # commit that carries the same patch (git patch-id); a doc row names no commit.
        red, green = self.two_commit_ticket()
        self.prs([{"number": 7, "body": self.evidence(
            f"| AC1 | t.T.test_a | `{red[:7]}` | python3 -m unittest |",
            f"| **AC2** | t.T.test_b | {green.upper()} | python3 -m unittest |",
            "| AC3 | doc | `docs/x.md` | \"a line\" |")}])

        result = self.rebase(TICKET)

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        new = self.remote_refs()[f"refs/heads/{TICKET}"]
        new_red = self.git("rev-parse", f"{new}^")
        self.assertEqual(self.red_lines(result), [
            f"Red commit: PR #7 AC1 names {red[:7]}, no longer on {TICKET}: now "
            f"{new_red[:12]} (the same patch, git patch-id)",
            f"Red commit: PR #7 AC2 names {green.upper()}, no longer on {TICKET}: now "
            f"{new[:12]} (the same patch, git patch-id)"])
        self.assertIn(self.PR_LIST, self.gh_calls())

    def test_a_red_commit_whose_patch_no_new_commit_carries_prints_no_match(self):
        # AC3: an empty red commit carries no patch, and a SHA git cannot read names none.
        red, _ = self.two_commit_ticket(red_text="")
        self.prs([{"number": 7, "body": self.evidence(
            f"| AC1 | t.T.test_a | {red[:12]} | python3 -m unittest |",
            "| AC2 | t.T.test_b | 0badc0d | python3 -m unittest |")}])

        result = self.rebase(TICKET)

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        lines = self.red_lines(result)
        self.assertEqual(lines[0], f"Red commit: PR #7 AC1 names {red[:12]}, no longer on "
                                   f"{TICKET}: no match")
        self.assertTrue(lines[1].startswith(f"Red commit: PR #7 AC2 names 0badc0d, no longer "
                                            f"on {TICKET}: no match ("), lines)
        self.assertEqual(len(lines), 2, lines)

    def test_a_body_without_a_stale_red_commit_prints_one_line_saying_so(self):
        # AC3: a body whose rows name no commit, or that has no evidence block.
        for body in (self.evidence("| AC1 | doc | `docs/x.md` | \"a line\" |"),
                     "## Context & Motivation\n- **Goal / Problem**: A thing.\n"):
            with self.subTest(body=body):
                self.setUp()
                self.two_commit_ticket()
                self.prs([{"number": 7, "body": body}])

                result = self.rebase(TICKET)

                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(self.red_lines(result), [
                    f"Red commits: PR #7 names no red commit that left {TICKET}."])

    def test_without_an_open_pr_or_a_readable_body_the_rebase_is_unchanged(self):
        # AC4: the rebase is pushed and exits 0 as before; one line says why the body was
        # not checked.
        for prs, reason in (([], f"no open PR has the head {TICKET}"),
                            (None, "`gh pr list` failed: fake gh: HTTP 502")):
            with self.subTest(prs=prs):
                self.setUp()
                old = self.ticket()
                self.git("branch", "-D", TICKET)
                self.advance_sprint()
                self.prs(prs)

                result = self.rebase(TICKET)

                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertNotEqual(self.remote_refs()[f"refs/heads/{TICKET}"], old)
                self.assertEqual(self.pushed(), [f"refs/heads/{TICKET}"])
                self.assertEqual(self.red_lines(result), [
                    f"Red commits: the PR body was not checked: {reason}."])

    def test_a_gh_or_git_that_fails_after_the_push_leaves_the_rebase_unchanged(self):
        # AC4: a gh that cannot run, a failing `git rev-list`, or a body that is no text still
        # exits 0 with the rebase pushed and one line saying why the body was not checked.
        passing = 'exec "$REAL_GIT" "$@"\n'
        cases = {"no gh": ("`gh` could not run", passing, None),
                 "rev-list": ("`git rev-list", 'if [ "$1" = rev-list ]; then exit 1; fi\n'
                              + passing, [{"number": 7, "body": "x"}]),
                 "body": ("no list of PRs", passing, [{"number": 7, "body": 5}])}
        for case, (reason, script, prs) in cases.items():
            with self.subTest(case=case):
                self.setUp()
                old = self.ticket()
                self.git("branch", "-D", TICKET)
                self.advance_sprint()
                self.config(rulesets="unavailable")  # no gh call before the push
                path = self.env["PATH"]
                fake = self.fake_git(script)
                # Without gh (`no gh`), PATH holds only the fake git: no gh can be found.
                self.env["PATH"] = str(fake) if prs is None else f"{fake}{os.pathsep}{path}"
                if prs is not None:
                    self.prs(prs)

                result = self.rebase(TICKET)
                self.env["PATH"] = path  # for the test's own git calls below

                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertNotEqual(self.remote_refs()[f"refs/heads/{TICKET}"], old)
                self.assertEqual(self.pushed(), [f"refs/heads/{TICKET}"])
                lines = self.red_lines(result)
                self.assertEqual(len(lines), 1, lines)
                self.assertTrue(lines[0].startswith(
                    "Red commits: the PR body was not checked: "), lines)
                self.assertIn(reason, lines[0])

    def test_a_conflict_pushes_nothing_and_names_the_hand_off(self):
        # AC2: the Lead's run stops, the remote is unchanged, and the files are named.
        self.ticket(name="README.md", text="Ticket readme\n")
        self.git("branch", "-D", TICKET)
        self.advance_sprint(name="README.md", text="Sprint readme\n")
        before = self.remote_refs()

        result = self.rebase(TICKET)

        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
        self.assertIn("README.md", result.stderr)
        self.assertIn("nothing was pushed", result.stderr)
        self.assertIn("--resolved", result.stderr)
        self.assertEqual(self.remote_refs(), before)
        self.assertEqual(self.pushed(), [])
        self.assertNotIn("rebase-ticket-", self.git("worktree", "list", "--porcelain"))

    # --- signed commits ------------------------------------------------------------------

    def test_unsigned_commit_is_refused_when_signatures_are_required(self):
        old = self.ticket()
        self.advance_sprint()
        self.rules([{"type": "required_signatures", "ruleset_id": 1}])

        result = self.rebase(TICKET)

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("unsigned", result.stderr)
        self.assertEqual(self.remote_refs()[f"refs/heads/{TICKET}"], old)
        self.assertEqual(self.pushed(), [])
        self.assertIn(["api", f"repos/{{owner}}/{{repo}}/rules/branches/{TICKET}", "--paginate"],
                      self.gh_calls())

    def test_unsigned_commit_of_a_held_branch_names_what_is_kept(self):
        old = self.ticket()
        sprint_tip = self.advance_sprint()
        held = self.tmp / "held-worktree"
        self.git("worktree", "add", str(held), TICKET)
        self.rules([{"type": "required_signatures", "ruleset_id": 1}])

        result = self.rebase(TICKET)

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("unsigned", result.stderr)
        self.assertNotIn("local only", result.stderr)
        self.assertIn(f"unchanged at {old}", result.stderr)
        self.assertIn("not kept", result.stderr)
        tip = re.search(r"their tip was ([0-9a-f]{40})", result.stderr)
        self.assertIsNotNone(tip, result.stderr)
        self.assertTrue(self.is_ancestor(sprint_tip, tip.group(1)))
        self.assertEqual(self.git("rev-parse", TICKET), old)
        self.assertEqual(self.git("rev-parse", "HEAD", cwd=held), old)
        self.assertEqual(self.remote_refs()[f"refs/heads/{TICKET}"], old)
        self.assertEqual(self.pushed(), [])

    def test_unsigned_commits_are_pushed_when_signatures_are_not_required(self):
        self.ticket()
        sprint_tip = self.advance_sprint()
        self.rules([{"type": "pull_request", "ruleset_id": 2}])

        result = self.rebase(TICKET)

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(self.is_ancestor(sprint_tip, self.remote_refs()[f"refs/heads/{TICKET}"],
                                         cwd=self.remote))

    @unittest.skipUnless(shutil.which("ssh-keygen"), "ssh-keygen is not installed")
    def test_signed_commits_are_pushed_when_signatures_are_required(self):
        key = self.tmp / "key"
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)],
                       check=True, capture_output=True)
        signers = self.tmp / "allowed_signers"
        signers.write_text(f"test@example.com {(self.tmp / 'key.pub').read_text()}")
        for name, value in (("gpg.format", "ssh"), ("user.signingkey", str(key)),
                            ("commit.gpgsign", "true"),
                            ("gpg.ssh.allowedSignersFile", str(signers))):
            self.git("config", name, value)
        self.ticket()
        sprint_tip = self.advance_sprint()
        self.rules([{"type": "required_signatures", "ruleset_id": 1}])

        result = self.rebase(TICKET)

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(self.is_ancestor(sprint_tip, self.remote_refs()[f"refs/heads/{TICKET}"],
                                         cwd=self.remote))

    def sign_with_ssh(self, trusted="key"):
        """Sign every commit with a throwaway SSH key; the signers file trusts `trusted`."""
        for name in ("key", "other"):
            subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f",
                            str(self.tmp / name)], check=True, capture_output=True)
        signers = self.tmp / "allowed_signers"
        signers.write_text(f"test@example.com {(self.tmp / f'{trusted}.pub').read_text()}")
        for name, value in (("gpg.format", "ssh"), ("user.signingkey", str(self.tmp / "key")),
                            ("commit.gpgsign", "true"),
                            ("gpg.ssh.allowedSignersFile", str(signers))):
            self.git("config", name, value)

    @unittest.skipUnless(shutil.which("ssh-keygen"), "ssh-keygen is not installed")
    def test_signature_that_cannot_be_checked_here_is_refused_and_named(self):
        self.sign_with_ssh()
        old = self.ticket()
        self.advance_sprint()
        self.rules([{"type": "required_signatures", "ruleset_id": 1}])
        # Without a signers file, git cannot check SSH signatures, and `%G?` shows the signed
        # commits as N, like unsigned ones (a missing GPG key shows as E).
        self.git("config", "--unset", "gpg.ssh.allowedSignersFile")

        result = self.rebase(TICKET)

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("could not be checked", result.stderr)
        self.assertIn("gpg.ssh.allowedSignersFile", result.stderr)
        self.assertNotIn("unsigned", result.stderr)
        self.assertEqual(self.remote_refs()[f"refs/heads/{TICKET}"], old)
        self.assertEqual(self.pushed(), [])

    @unittest.skipUnless(shutil.which("ssh-keygen"), "ssh-keygen is not installed")
    def test_signature_of_a_key_the_signers_file_does_not_trust_is_refused(self):
        self.sign_with_ssh(trusted="other")
        old = self.ticket()
        self.advance_sprint()
        self.rules([{"type": "required_signatures", "ruleset_id": 1}])

        result = self.rebase(TICKET)

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("unknown validity", result.stderr)
        self.assertIn("not pushed", result.stderr)
        self.assertEqual(self.remote_refs()[f"refs/heads/{TICKET}"], old)
        self.assertEqual(self.pushed(), [])

    def test_only_a_good_signature_is_accepted(self):
        rebaser = load("rebase_ticket_signatures", REBASER)
        self.assertIsNone(rebaser.signature_problem("G"))
        expected = {"R": "revoked", "B": "bad", "N": "unsigned", "X": "expired",
                    "Y": "expired", "U": "unknown validity", "E": "could not be checked",
                    "?": "unrecognized"}
        for code, words in expected.items():
            with self.subTest(code=code):
                problem = rebaser.signature_problem(code)
                self.assertIsNotNone(problem)
                self.assertIn(words, problem)
        self.assertIn("allowedSignersFile", rebaser.signature_problem("E"))
        self.assertNotIn("unsigned", rebaser.signature_problem("E"))

    def test_unreadable_rules_refuse_the_push(self):
        old = self.ticket()
        self.advance_sprint()
        self.rules(None)

        result = self.rebase(TICKET)

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(self.remote_refs()[f"refs/heads/{TICKET}"], old)
        self.assertEqual(self.git("rev-parse", TICKET), old)


    # --- plans without rulesets (#226, #294) ---------------------------------------------

    def rules_calls(self):
        return [call for call in self.gh_calls()
                if any("/rules/branches/" in arg for arg in call)]

    def test_without_rulesets_signatures_are_required_when_the_config_requires_them(self):
        old = self.ticket()
        self.advance_sprint()
        self.config(rulesets="unavailable", require_signed_commits=True)
        self.rules(None)  # reading the rules would fail, as HTTP 403 does on such a plan

        result = self.rebase(TICKET)

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("unsigned", result.stderr)
        self.assertEqual(self.rules_calls(), [])
        self.assertEqual(self.remote_refs()[f"refs/heads/{TICKET}"], old)
        self.assertEqual(self.pushed(), [])

    def test_without_rulesets_unsigned_commits_are_pushed_unless_the_config_requires_them(self):
        for settings in ({"rulesets": "unavailable", "require_signed_commits": False},
                         {"rulesets": "unavailable"}):
            with self.subTest(settings=settings):
                self.setUp()
                self.ticket()
                sprint_tip = self.advance_sprint()
                self.config(**settings)
                self.rules(None)

                result = self.rebase(TICKET)

                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(self.rules_calls(), [])
                self.assertTrue(self.is_ancestor(
                    sprint_tip, self.remote_refs()[f"refs/heads/{TICKET}"], cwd=self.remote))

    def test_available_rulesets_let_the_rules_decide(self):
        old = self.ticket()
        self.advance_sprint()
        self.config(rulesets="available", require_signed_commits=False)
        self.rules([{"type": "required_signatures", "ruleset_id": 1}])

        result = self.rebase(TICKET)

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("unsigned", result.stderr)
        self.assertNotEqual(self.rules_calls(), [])
        self.assertEqual(self.remote_refs()[f"refs/heads/{TICKET}"], old)

    def test_an_unknown_rulesets_value_is_refused_before_anything_changes(self):
        old = self.ticket()
        self.advance_sprint()
        before = self.git("for-each-ref", "--format=%(refname) %(objectname)")
        remote_before = self.remote_refs()
        for value in ("none", True, None):
            with self.subTest(value=value):
                self.config(rulesets=value)

                result = self.rebase(TICKET)

                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn("unknown rulesets value", result.stderr)
                self.assertEqual(self.gh_calls(), [])
                self.assertEqual(self.git("for-each-ref",
                                          "--format=%(refname) %(objectname)"), before)
                self.assertEqual(self.git("rev-parse", TICKET), old)
                self.assertEqual(self.remote_refs(), remote_before)
                self.assertEqual(self.pushed(), [])

    def test_an_unreadable_config_is_refused_before_anything_changes(self):
        old = self.ticket()
        self.advance_sprint()
        self.config_path.write_text("{not json")

        result = self.rebase(TICKET)

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(str(self.config_path), result.stderr)
        self.assertEqual(self.gh_calls(), [])
        self.assertEqual(self.git("rev-parse", TICKET), old)
        self.assertEqual(self.pushed(), [])

    # --- a stale local branch (#423) -----------------------------------------------------

    def push_detached(self, name="round2.txt"):
        """A later round: commit on a detached checkout and push it to the ticket branch."""
        detached = self.tmp / f"detached-{name}"
        self.git("worktree", "add", "--detach", str(detached), f"origin/{TICKET}")
        tip = self.commit(name, "round 2\n", cwd=detached)
        self.git("push", "origin", f"HEAD:refs/heads/{TICKET}", cwd=detached)
        return detached, tip

    def test_stale_local_branch_is_rebased_from_the_remote_tip(self):
        old = self.ticket()
        _, remote_tip = self.push_detached()
        sprint_tip = self.advance_sprint()

        result = self.rebase(TICKET)

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        new = self.remote_refs()[f"refs/heads/{TICKET}"]
        self.assertTrue(self.is_ancestor(sprint_tip, new, cwd=self.remote))
        subjects = self.git("log", "--format=%s", f"{sprint_tip}..{new}").splitlines()
        self.assertEqual(subjects, ["change round2.txt", "change ticket.txt"])
        self.assertIn(f"origin/{TICKET}", result.stdout)
        self.assertIn(remote_tip[:12], result.stdout)
        self.assertIn("stale", result.stdout)
        self.assertIn(f"--force-with-lease={TICKET}:{remote_tip}", result.stdout)
        self.assertEqual(self.pushed(), [f"refs/heads/{TICKET}"])
        # The stale local branch holds nothing the remote lacks; it is left as it was.
        self.assertEqual(self.git("rev-parse", TICKET), old)
        self.assertEqual(self.git("branch", "--show-current"), SPRINT)

    def test_stale_local_branch_held_by_another_worktree_is_rebased(self):
        old = self.ticket()
        held = self.tmp / "held-worktree"
        self.git("worktree", "add", str(held), TICKET)
        _, remote_tip = self.push_detached()
        sprint_tip = self.advance_sprint()

        result = self.rebase(TICKET)

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        new = self.remote_refs()[f"refs/heads/{TICKET}"]
        self.assertTrue(self.is_ancestor(sprint_tip, new, cwd=self.remote))
        self.assertFalse(self.is_ancestor(remote_tip, new))  # rebased, not kept as it was
        subjects = self.git("log", "--format=%s", f"{sprint_tip}..{new}").splitlines()
        self.assertEqual(subjects, ["change round2.txt", "change ticket.txt"])
        self.assertIn(f"--force-with-lease={TICKET}:{remote_tip}", result.stdout)
        self.assertIn("stale", result.stdout)
        self.assertEqual(self.git("rev-parse", "HEAD", cwd=held), old)
        self.assertEqual(self.git("rev-parse", TICKET), old)

    def test_without_a_local_branch_the_remote_tip_is_rebased_and_pushed_with_a_lease(self):
        # Every Implementer round works detached (template ADR 0067): no local ticket branch.
        self.ticket()
        _, remote_tip = self.push_detached()
        self.git("branch", "-D", TICKET)
        sprint_tip = self.advance_sprint()

        result = self.rebase(TICKET)

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        new = self.remote_refs()[f"refs/heads/{TICKET}"]
        self.assertTrue(self.is_ancestor(sprint_tip, new, cwd=self.remote))
        subjects = self.git("log", "--format=%s", f"{sprint_tip}..{new}").splitlines()
        self.assertEqual(subjects, ["change round2.txt", "change ticket.txt"])
        self.assertIn(f"Using origin/{TICKET} at {remote_tip[:12]}", result.stdout)
        self.assertIn("no local", result.stdout)
        self.assertIn(f"--force-with-lease={TICKET}:{remote_tip}", result.stdout)
        self.assertEqual(self.pushed(), [f"refs/heads/{TICKET}"])
        # No local branch is created, and the checkout it ran from is where it was.
        self.assertEqual(self.git("branch", "--list", TICKET), "")
        self.assertEqual(self.git("branch", "--show-current"), SPRINT)
        # The temporary worktree it rebased in is gone.
        self.assertNotIn("rebase-ticket-", self.git("worktree", "list", "--porcelain"))

    def test_without_a_local_or_remote_branch_it_refuses(self):
        self.git("push", "origin", f"{SPRINT}:refs/heads/{TICKET}")
        self.git("push", "origin", "--delete", TICKET)

        result = self.rebase(TICKET)

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(f"no local branch {TICKET}", result.stderr)
        self.assertIn(f"origin/{TICKET}", result.stderr)

    def test_local_branch_ahead_of_the_remote_uses_the_local_tip(self):
        self.ticket()
        self.git("switch", TICKET)
        local = self.commit("local.txt", "local\n")
        self.git("switch", SPRINT)
        sprint_tip = self.advance_sprint()

        result = self.rebase(TICKET)

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        new = self.remote_refs()[f"refs/heads/{TICKET}"]
        self.assertTrue(self.is_ancestor(sprint_tip, new, cwd=self.remote))
        self.assertEqual(self.git("log", "-1", "--format=%s", new), "change local.txt")
        self.assertEqual(self.git("rev-parse", TICKET), new)
        self.assertIn(f"local {TICKET}", result.stdout)
        self.assertNotEqual(new, local)

    # --- --resolved: a conflict resolved by hand (#423) ----------------------------------

    def resolved_by_hand(self, cwd=None, branch=TICKET, sprint=SPRINT):
        """Rebase the ticket by hand onto the sprint branch through a conflict, and resolve it.

        Returns the remote ticket tip the rebase started from (the reviewed head).
        """
        where = Path(cwd or self.repo)
        expected = self.git("rev-parse", f"origin/{branch}", cwd=where)
        result = subprocess.run(["git", "rebase", "--no-update-refs", f"origin/{sprint}"],
                                cwd=where, env=self.env, capture_output=True, text=True,
                                check=False)
        self.assertNotEqual(result.returncode, 0, "the rebase was expected to conflict")
        (where / "same.txt").write_text("sprint\nticket\n")
        self.git("add", "same.txt", cwd=where)
        self.git("-c", "core.editor=true", "rebase", "--continue", cwd=where)
        return expected

    def conflicting_ticket(self):
        old = self.ticket(name="same.txt", text="ticket\n")
        sprint_tip = self.advance_sprint(name="same.txt", text="sprint\n")
        self.git("switch", TICKET)
        return old, sprint_tip

    def test_resolved_branch_is_pushed_with_a_lease_on_the_named_remote_tip(self):
        old, sprint_tip = self.conflicting_ticket()
        expected = self.resolved_by_hand()
        local = self.git("rev-parse", TICKET)

        result = self.rebase(TICKET, "--resolved", expected)

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(expected, old)
        self.assertEqual(self.remote_refs()[f"refs/heads/{TICKET}"], local)
        self.assertTrue(self.is_ancestor(sprint_tip, local))
        self.assertIn(f"--force-with-lease={TICKET}:{expected}", result.stdout)
        self.assertEqual(self.pushed(), [f"refs/heads/{TICKET}"])
        self.assertEqual(self.git("branch", "--show-current"), TICKET)

    def test_resolved_from_a_detached_checkout_pushes_its_head(self):
        # The branch is held by the first round's worktree; a later round works detached.
        old = self.ticket(name="same.txt", text="ticket\n")
        sprint_tip = self.advance_sprint(name="same.txt", text="sprint\n")
        held = self.tmp / "held-worktree"
        self.git("worktree", "add", str(held), TICKET)
        detached = self.tmp / "detached"
        self.git("worktree", "add", "--detach", str(detached), f"origin/{TICKET}")
        expected = self.resolved_by_hand(cwd=detached)
        head = self.git("rev-parse", "HEAD", cwd=detached)

        result = self.rebase(TICKET, "--resolved", expected, cwd=detached)

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.remote_refs()[f"refs/heads/{TICKET}"], head)
        self.assertTrue(self.is_ancestor(sprint_tip, head))
        self.assertEqual(self.git("rev-parse", "HEAD", cwd=held), old)

    def assert_resolved_refused(self, result, remote_tip, *words):
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        for word in words:
            self.assertIn(word, result.stderr)
        self.assertEqual(self.remote_refs()[f"refs/heads/{TICKET}"], remote_tip)
        self.assertEqual(self.pushed(), [])

    def test_resolved_refuses_a_remote_that_moved_from_the_named_tip(self):
        self.conflicting_ticket()
        expected = self.resolved_by_hand()
        other = self.tmp / "other"
        self.git("clone", "-b", TICKET, str(self.remote), str(other), cwd=self.tmp)
        theirs = self.commit("other.txt", "other\n", cwd=other)
        self.git("push", "origin", TICKET, cwd=other)

        result = self.rebase(TICKET, "--resolved", expected)

        self.assert_resolved_refused(result, theirs, f"origin/{TICKET}", theirs[:12])

    def test_resolved_refuses_a_branch_without_the_current_sprint_tip(self):
        old, _ = self.conflicting_ticket()
        expected = self.resolved_by_hand()
        self.git("switch", SPRINT)
        self.advance_sprint(name="later.txt", text="later\n")
        self.git("switch", TICKET)

        result = self.rebase(TICKET, "--resolved", expected)

        self.assert_resolved_refused(result, old, f"origin/{SPRINT}")

    def test_resolved_refuses_different_subjects(self):
        old, _ = self.conflicting_ticket()
        expected = self.resolved_by_hand()
        self.git("commit", "--amend", "-m", "something else")

        result = self.rebase(TICKET, "--resolved", expected)

        self.assert_resolved_refused(result, old, "subject", "something else")

    def test_resolved_refuses_a_different_number_of_commits(self):
        old, _ = self.conflicting_ticket()
        expected = self.resolved_by_hand()
        self.commit("extra.txt", "extra\n")

        result = self.rebase(TICKET, "--resolved", expected)

        self.assert_resolved_refused(result, old, "2 commit", "1 commit")

    def test_resolved_refuses_a_dirty_checkout(self):
        old, _ = self.conflicting_ticket()
        expected = self.resolved_by_hand()
        (self.repo / "same.txt").write_text("uncommitted\n")

        result = self.rebase(TICKET, "--resolved", expected)

        self.assert_resolved_refused(result, old, "uncommitted")

    def test_resolved_refuses_unsigned_commits_when_signatures_are_required(self):
        old, _ = self.conflicting_ticket()
        expected = self.resolved_by_hand()
        self.rules([{"type": "required_signatures", "ruleset_id": 1}])

        result = self.rebase(TICKET, "--resolved", expected)

        self.assert_resolved_refused(result, old, "unsigned")

    def test_resolved_refuses_a_checkout_on_another_branch(self):
        old, _ = self.conflicting_ticket()
        expected = self.resolved_by_hand()
        self.git("switch", SPRINT)
        self.git("switch", "-c", "feat/ticket-1.2-other")

        result = self.rebase(TICKET, "--resolved", expected)

        self.assert_resolved_refused(result, old, "feat/ticket-1.2-other")

    # --- --rewrite: a reviewed history rewrite with an identical tree (#463) -------------

    def reviewed_ticket(self):
        """A ticket of two commits on the sprint branch, pushed: the reviewed head."""
        self.git("switch", "-c", TICKET, SPRINT)
        self.commit("a.txt", "a\n")
        reviewed = self.commit("b.txt", "b\n")
        self.git("push", "-u", "origin", TICKET)
        return reviewed

    def squash(self, message="feat(thing): add a and b", *options, cwd=None):
        """Rewrite the ticket's commits since the sprint branch into one commit."""
        self.git("reset", "--soft", SPRINT, cwd=cwd)
        self.git("commit", "-m", message, *options, cwd=cwd)
        return self.git("rev-parse", "HEAD", cwd=cwd)

    def assert_rewrite_refused(self, result, reviewed, *words):
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        for word in words:
            self.assertIn(word, result.stderr)
        self.assertEqual(self.remote_refs()[f"refs/heads/{TICKET}"], reviewed)
        self.assertEqual(self.pushed(), [])

    def test_rewrite_with_an_identical_tree_is_pushed_with_a_lease_on_the_reviewed_head(self):
        reviewed = self.reviewed_ticket()
        new = self.squash()

        result = self.rebase(TICKET, "--rewrite", "--reviewed", reviewed)

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.remote_refs()[f"refs/heads/{TICKET}"], new)
        self.assertIn(f"--force-with-lease={TICKET}:{reviewed}", result.stdout)
        self.assertEqual(self.pushed(), [f"refs/heads/{TICKET}"])
        self.assertIn("identical patch", result.stdout)
        self.assertIn(reviewed, result.stdout)

    def test_rewrite_from_a_detached_checkout_pushes_its_head(self):
        reviewed = self.reviewed_ticket()
        self.git("switch", SPRINT)
        held = self.tmp / "held-worktree"
        self.git("worktree", "add", str(held), TICKET)
        detached = self.tmp / "detached"
        self.git("worktree", "add", "--detach", str(detached), f"origin/{TICKET}")
        new = self.squash(cwd=detached)

        result = self.rebase(TICKET, "--rewrite", "--reviewed", reviewed, cwd=detached)

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.remote_refs()[f"refs/heads/{TICKET}"], new)
        self.assertEqual(self.git("rev-parse", "HEAD", cwd=held), reviewed)

    def test_rewrite_refuses_a_differing_tree_and_names_the_paths(self):
        reviewed = self.reviewed_ticket()
        self.git("reset", "--soft", SPRINT)
        (self.repo / "b.txt").write_text("changed\n")
        (self.repo / "c.txt").write_text("new\n")
        self.git("add", "b.txt")
        self.git("add", "c.txt")
        self.git("commit", "-m", "feat(thing): add a, b and c")

        result = self.rebase(TICKET, "--rewrite", "--reviewed", reviewed)

        self.assert_rewrite_refused(result, reviewed, "tree", "b.txt", "c.txt")
        self.assertNotIn("a.txt", result.stderr)

    def test_rewrite_refuses_a_tree_that_a_diff_setting_hides(self):
        # The tree ids are compared, not a diff (#496): diff.ignoreSubmodules hides a gitlink.
        reviewed = self.reviewed_ticket()
        self.git("reset", "--soft", SPRINT)
        self.git("update-index", "--add", "--cacheinfo", f"160000,{reviewed},sub")
        self.git("commit", "-m", "feat(thing): add a and b")
        self.git("config", "diff.ignoreSubmodules", "all")

        result = self.rebase(TICKET, "--rewrite", "--reviewed", reviewed)

        self.assert_rewrite_refused(result, reviewed, "tree", "sub")

    def test_rewrite_of_the_reviewed_head_itself_pushes_nothing(self):
        reviewed = self.reviewed_ticket()

        result = self.rebase(TICKET, "--rewrite", "--reviewed", reviewed)

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("nothing to push", result.stdout)
        self.assertEqual(self.remote_refs()[f"refs/heads/{TICKET}"], reviewed)
        self.assertEqual(self.pushed(), [])

    def test_rewrite_accepts_an_abbreviated_reviewed_sha_and_leases_the_full_one(self):
        reviewed = self.reviewed_ticket()
        new = self.squash()

        result = self.rebase(TICKET, "--rewrite", "--reviewed", reviewed[:9])

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.remote_refs()[f"refs/heads/{TICKET}"], new)
        self.assertIn(f"--force-with-lease={TICKET}:{reviewed}", result.stdout)

    def test_rewrite_refuses_an_abbreviated_sha_of_another_commit(self):
        reviewed = self.reviewed_ticket()
        first = self.git("rev-parse", "HEAD~1")
        self.squash()

        result = self.rebase(TICKET, "--rewrite", "--reviewed", first[:9])

        self.assert_rewrite_refused(result, reviewed, f"origin/{TICKET}", first[:9])

    def test_rewrite_says_how_merge_commit_subjects_are_checked(self):
        doc = load("rebase_ticket_doc", REBASER).__doc__
        self.assertIn("merge commit", doc)

    def test_rewrite_refuses_a_remote_that_moved_since_the_reviewed_head(self):
        reviewed = self.reviewed_ticket()
        other = self.tmp / "other"
        self.git("clone", "-b", TICKET, str(self.remote), str(other), cwd=self.tmp)
        theirs = self.commit("other.txt", "other\n", cwd=other)
        self.git("push", "origin", TICKET, cwd=other)
        self.git("fetch", "origin")
        self.git("reset", "--soft", SPRINT)
        self.git("commit", "-m", "feat(thing): add a and b")

        result = self.rebase(TICKET, "--rewrite", "--reviewed", reviewed)

        self.assert_rewrite_refused(result, theirs, f"origin/{TICKET}", theirs[:12])

    def test_rewrite_refuses_a_changed_merge_base(self):
        reviewed = self.reviewed_ticket()
        self.squash()
        self.git("switch", SPRINT)
        self.advance_sprint()
        self.git("switch", TICKET)
        self.git("rebase", "--no-update-refs", SPRINT)

        result = self.rebase(TICKET, "--rewrite", "--reviewed", reviewed)

        self.assert_rewrite_refused(result, reviewed, "merge base")

    def test_rewrite_refuses_commits_that_fail_the_subject_checks(self):
        cases = (
            ("too long", {}, "feat(thing): " + "x" * 70, "commit_subject_max"),
            ("repeated type", {}, "feat(feat): add a and b", "repeat"),
            ("unlisted scope", {"git_scopes": ["scripts"]}, "feat(thing): add a and b",
             "git_scopes"),
        )
        for name, config, message, word in cases:
            with self.subTest(case=name):
                self.setUp()
                self.config(**config)
                reviewed = self.reviewed_ticket()
                self.squash(message)

                result = self.rebase(TICKET, "--rewrite", "--reviewed", reviewed)

                self.assert_rewrite_refused(result, reviewed, word)

    def test_rewrite_refuses_ai_attribution_and_ai_identities(self):
        cases = (
            ("trailer", ("-m", "Co-Authored-By: Claude <noreply@anthropic.com>"), "attribution"),
            ("author", ("--author", "Claude <noreply@anthropic.com>"), "noreply@anthropic.com"),
        )
        for name, options, word in cases:
            with self.subTest(case=name):
                self.setUp()
                reviewed = self.reviewed_ticket()
                self.squash("feat(thing): add a and b", *options)

                result = self.rebase(TICKET, "--rewrite", "--reviewed", reviewed)

                self.assert_rewrite_refused(result, reviewed, word)

    def test_rewrite_refuses_unsigned_commits_when_signatures_are_required(self):
        reviewed = self.reviewed_ticket()
        self.squash()
        self.rules([{"type": "required_signatures", "ruleset_id": 1}])

        result = self.rebase(TICKET, "--rewrite", "--reviewed", reviewed)

        self.assert_rewrite_refused(result, reviewed, "unsigned")

    def test_rewrite_refuses_a_dirty_checkout(self):
        reviewed = self.reviewed_ticket()
        self.squash()
        (self.repo / "a.txt").write_text("uncommitted\n")

        result = self.rebase(TICKET, "--rewrite", "--reviewed", reviewed)

        self.assert_rewrite_refused(result, reviewed, "uncommitted")

    def test_rewrite_refuses_branches_that_are_not_ticket_branches(self):
        self.ticket()
        before = self.remote_refs()
        for branch, reason in ((SPRINT, "not a ticket branch"), ("dev", "not a ticket branch"),
                               ("hotfix/0.22.1-notes-link", "is a hotfix branch"),
                               ("chore/hotfix-0.22.1-into-dev", "hotfix back-merge branch")):
            with self.subTest(branch=branch):
                result = self.rebase(branch, "--rewrite", "--reviewed", "0" * 40)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn(reason, result.stderr)
        self.assertEqual(self.remote_refs(), before)
        self.assertEqual(self.gh_calls(), [])

    def test_rewrite_needs_the_reviewed_head_and_excludes_resolved(self):
        for args in (("--rewrite",), ("--reviewed", "0" * 40),
                     ("--rewrite", "--reviewed", "0" * 40, "--resolved", "0" * 40)):
            with self.subTest(args=args):
                result = self.rebase(TICKET, *args)
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertEqual(self.gh_calls(), [])

    # --- a revived ticket from an earlier sprint (#461) ----------------------------------

    OLD_SPRINT = "feat/sprint-33-old"
    NEW_SPRINT = "feat/sprint-34-new"
    REVIVED = "fix/ticket-33.5-parse"

    def sprint_issue(self, number, branch, state="open"):
        return {"number": number, "labels": [{"name": "sprint"}], "state": state,
                "repository_url": "https://api.github.com/repos/acme/app",
                "body": f"**Sprint branch**: `{branch}`\n**Goal**: ship it\n"}

    def ticket_issue(self, number, branch, state="open", repo="acme/app"):
        return {"number": number, "state": state,
                "repository_url": f"https://api.github.com/repos/{repo}",
                "body": f"**Ticket branch**: `{branch}`\n\n## Problem\n"}

    def revived_ticket(self, name="parse.txt", text="parse\n", linked=True):
        """A Sprint 33 ticket, parked under its sprint issue #330; Sprint 34 starts later.

        Linked, its issue #335 has been moved under the Sprint 34 issue #340
        (`sprint_issues.py 340 335 --move --apply`); not linked, it still hangs under #330.
        """
        for sprint in (self.OLD_SPRINT, self.NEW_SPRINT):
            self.git("switch", "-c", sprint, SPRINT)
            self.git("push", "-u", "origin", sprint)
        old = self.ticket(self.REVIVED, name=name, text=text, start=self.OLD_SPRINT)
        subs = [self.ticket_issue(341, "feat/ticket-34.1-other")]
        revived = self.ticket_issue(335, self.REVIVED)
        if linked:
            subs.append(revived)
        self.issues(sprints=[self.sprint_issue(330, self.OLD_SPRINT),
                             self.sprint_issue(340, self.NEW_SPRINT)],
                    subs={"330": [] if linked else [revived], "340": subs})
        return old

    def test_a_revived_ticket_from_an_earlier_sprint_rebases_with_onto(self):
        old = self.revived_ticket()
        sprint_tip = self.advance_sprint(name="new.txt", sprint=self.NEW_SPRINT)

        result = self.rebase(self.REVIVED, "--onto", self.NEW_SPRINT)

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        new = self.remote_refs()[f"refs/heads/{self.REVIVED}"]
        self.assertTrue(self.is_ancestor(sprint_tip, new, cwd=self.remote))
        self.assertIn(f"--force-with-lease={self.REVIVED}:{old}", result.stdout)
        self.assertEqual(self.pushed(), [f"refs/heads/{self.REVIVED}"])
        self.assertIn("#335", result.stdout)
        self.assertIn("#340", result.stdout)

    def test_a_lettered_branch_revives_under_the_issue_of_its_ticket_number(self):
        # A split ticket's later branch (36.1b, #487) keeps the issue that names 36.1 (#512).
        lettered = "docs/ticket-33.5b-parse-docs"
        for sprint in (self.OLD_SPRINT, self.NEW_SPRINT):
            self.git("switch", "-c", sprint, SPRINT)
            self.git("push", "-u", "origin", sprint)
        old = self.ticket(lettered, name="docs.txt", start=self.OLD_SPRINT)
        self.advance_sprint(name="new.txt", sprint=self.NEW_SPRINT)
        before = self.remote_refs()
        cases = {self.REVIVED: 0, "fix/ticket-33.5a-parse": 0, lettered: 0,
                 "fix/ticket-33.5c-parse": 1, "fix/ticket-33.4-parse": 1,
                 "fix/ticket-33.50-parse": 1, "fix/ticket-3.5-parse": 1}
        for named, code in cases.items():
            with self.subTest(named=named):
                self.issues(sprints=[self.sprint_issue(330, self.OLD_SPRINT),
                                     self.sprint_issue(340, self.NEW_SPRINT)],
                            subs={"330": [], "340": [self.ticket_issue(335, named)]})

                result = self.rebase(lettered, "--onto", self.NEW_SPRINT)

                self.assertEqual(result.returncode, code, result.stdout + result.stderr)
                if code:
                    self.assertEqual(self.remote_refs(), before)
                    self.assertEqual(self.git("rev-parse", lettered), old)
                    # The refusal names the ticket ids the line may also name.
                    self.assertIn("ticket 33.5 or 33.5a", result.stdout + result.stderr)
                else:
                    self.assertIn("#335", result.stdout)
                    self.git("push", "--force", "origin", f"{old}:refs/heads/{lettered}")
                    self.git("fetch", "origin")
                    self.git("branch", "--force", lettered, old)

    def test_a_ticket_not_linked_to_the_sprint_is_still_refused(self):
        old = self.revived_ticket(linked=False)
        unlinked = {"the ticket is not a sub-issue of the sprint": None,
                    "no sprint issue names the sprint branch": dict(
                        sprints=[self.sprint_issue(330, self.OLD_SPRINT)], subs={}),
                    "the sub-issue names another branch": dict(
                        sprints=[self.sprint_issue(340, self.NEW_SPRINT)],
                        subs={"340": [self.ticket_issue(335, "fix/ticket-33.5-other")]}),
                    "two sprint issues name the sprint branch": dict(
                        sprints=[self.sprint_issue(340, self.NEW_SPRINT),
                                 self.sprint_issue(342, self.NEW_SPRINT)],
                        subs={"340": [self.ticket_issue(335, self.REVIVED)],
                              "342": [self.ticket_issue(335, self.REVIVED)]})}
        self.advance_sprint(name="new.txt", sprint=self.NEW_SPRINT)
        before = self.remote_refs()
        for case, issues in unlinked.items():
            with self.subTest(case=case):
                if issues is not None:
                    self.issues(**issues)

                result = self.rebase(self.REVIVED, "--onto", self.NEW_SPRINT)

                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn(self.NEW_SPRINT, result.stderr)
                self.assertIn("feat/sprint-33-", result.stderr)
                self.assertIn("link", result.stderr)
                self.assertIn("scripts/sprint_issues.py <sprint-issue> <ticket-issue> --move "
                              "--apply", result.stderr)
                self.assertIn("rename", result.stderr)
                self.assertIn("new PR", result.stderr)
                self.assertEqual(self.remote_refs(), before)
                self.assertEqual(self.git("rev-parse", self.REVIVED), old)

    def test_a_revived_ticket_is_refused_when_gh_cannot_read_the_issues(self):
        old = self.revived_ticket()
        self.advance_sprint(name="new.txt", sprint=self.NEW_SPRINT)
        self.issues(unreadable=True)
        before = self.remote_refs()

        result = self.rebase(self.REVIVED, "--onto", self.NEW_SPRINT)

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("could not be read", result.stderr)
        self.assertEqual(self.remote_refs(), before)
        self.assertEqual(self.git("rev-parse", self.REVIVED), old)

    def test_a_revived_ticket_is_refused_when_gh_cannot_read_the_sub_issues(self):
        old = self.revived_ticket()
        self.advance_sprint(name="new.txt", sprint=self.NEW_SPRINT)
        self.issues(sprints=[self.sprint_issue(340, self.NEW_SPRINT)],
                    subs={"340": [self.ticket_issue(335, self.REVIVED)]}, fail_subs=True)
        before = self.remote_refs()

        result = self.rebase(self.REVIVED, "--onto", self.NEW_SPRINT)

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("the sub-issues of #340 could not be read", result.stderr)
        self.assertEqual(self.remote_refs(), before)
        self.assertEqual(self.git("rev-parse", self.REVIVED), old)
        self.assertEqual([call for call in self.gh_calls() if "/rules/" in " ".join(call)], [])

    def test_a_revived_ticket_on_a_later_page_of_sub_issues_is_found(self):
        self.revived_ticket()
        sprint_tip = self.advance_sprint(name="new.txt", sprint=self.NEW_SPRINT)
        others = [self.ticket_issue(n, f"feat/ticket-34.{n - 340}-other") for n in (341, 342)]
        self.issues(sprints=[self.sprint_issue(330, self.OLD_SPRINT),
                             self.sprint_issue(340, self.NEW_SPRINT)],
                    subs={"340": [*others, self.ticket_issue(335, self.REVIVED)]}, paged=True)

        result = self.rebase(self.REVIVED, "--onto", self.NEW_SPRINT)

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        new = self.remote_refs()[f"refs/heads/{self.REVIVED}"]
        self.assertTrue(self.is_ancestor(sprint_tip, new, cwd=self.remote))
        self.assertIn("#335", result.stdout)

    def test_a_closed_or_foreign_issue_does_not_revive_a_ticket(self):
        old = self.revived_ticket()
        self.advance_sprint(name="new.txt", sprint=self.NEW_SPRINT)
        before = self.remote_refs()
        sprint = self.sprint_issue(340, self.NEW_SPRINT)
        ticket = self.ticket_issue(335, self.REVIVED)
        cases = {"the ticket issue is closed": (
                     [sprint], [self.ticket_issue(335, self.REVIVED, state="closed")],
                     "#335 is closed"),
                 "the sprint issue is closed": (
                     [self.sprint_issue(340, self.NEW_SPRINT, state="closed")], [ticket],
                     "#340 is closed"),
                 "the ticket issue is in another repository": (
                     [sprint], [self.ticket_issue(335, self.REVIVED, repo="acme/fork")],
                     "another repository")}
        for case, (sprints, subs, words) in cases.items():
            with self.subTest(case=case):
                self.issues(sprints=sprints, subs={"340": subs})

                result = self.rebase(self.REVIVED, "--onto", self.NEW_SPRINT)

                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn(words, result.stderr)
                self.assertEqual(self.remote_refs(), before)
                self.assertEqual(self.git("rev-parse", self.REVIVED), old)

    def test_a_ticket_of_a_later_sprint_is_refused_onto_an_earlier_sprint(self):
        """A ticket is revived from an earlier sprint into a later one, never backwards."""
        self.revived_ticket()
        later = "feat/ticket-34.2-later"
        old = self.ticket(later, name="later.txt", start=self.NEW_SPRINT)
        self.issues(sprints=[self.sprint_issue(330, self.OLD_SPRINT)],
                    subs={"330": [self.ticket_issue(342, later)]})
        self.advance_sprint(name="old.txt", sprint=self.OLD_SPRINT)
        before = self.remote_refs()

        result = self.rebase(later, "--onto", self.OLD_SPRINT)

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("earlier sprint", result.stderr)
        self.assertEqual(self.remote_refs(), before)
        self.assertEqual(self.git("rev-parse", later), old)
        self.assertEqual(self.gh_calls(), [])

    def test_a_revived_ticket_with_a_stale_local_ref_is_rebased_from_the_remote_tip(self):
        old = self.revived_ticket()
        detached = self.tmp / "detached-revived"
        self.git("worktree", "add", "--detach", str(detached), f"origin/{self.REVIVED}")
        remote_tip = self.commit("round2.txt", "round 2\n", cwd=detached)
        self.git("push", "origin", f"HEAD:refs/heads/{self.REVIVED}", cwd=detached)
        sprint_tip = self.advance_sprint(name="new.txt", sprint=self.NEW_SPRINT)

        result = self.rebase(self.REVIVED, "--onto", f"origin/{self.NEW_SPRINT}")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        new = self.remote_refs()[f"refs/heads/{self.REVIVED}"]
        self.assertTrue(self.is_ancestor(sprint_tip, new, cwd=self.remote))
        subjects = self.git("log", "--format=%s", f"{sprint_tip}..{new}").splitlines()
        self.assertEqual(subjects, ["change round2.txt", "change parse.txt"])
        self.assertIn("stale", result.stdout)
        self.assertIn(f"--force-with-lease={self.REVIVED}:{remote_tip}", result.stdout)
        self.assertEqual(self.git("rev-parse", self.REVIVED), old)

    def test_a_revived_ticket_resolved_by_hand_is_pushed_with_resolved(self):
        old = self.revived_ticket(name="same.txt", text="ticket\n")
        sprint_tip = self.advance_sprint(name="same.txt", text="sprint\n", sprint=self.NEW_SPRINT)
        self.git("switch", self.REVIVED)
        expected = self.resolved_by_hand(branch=self.REVIVED, sprint=self.NEW_SPRINT)
        local = self.git("rev-parse", self.REVIVED)

        result = self.rebase(self.REVIVED, "--resolved", expected, "--onto", self.NEW_SPRINT)

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(expected, old)
        self.assertEqual(self.remote_refs()[f"refs/heads/{self.REVIVED}"], local)
        self.assertTrue(self.is_ancestor(sprint_tip, local))
        self.assertIn(f"--force-with-lease={self.REVIVED}:{expected}", result.stdout)

    def test_resolved_refuses_a_ticket_not_linked_to_the_sprint(self):
        old = self.revived_ticket(name="same.txt", text="ticket\n", linked=False)
        self.advance_sprint(name="same.txt", text="sprint\n", sprint=self.NEW_SPRINT)
        self.git("switch", self.REVIVED)
        expected = self.resolved_by_hand(branch=self.REVIVED, sprint=self.NEW_SPRINT)

        result = self.rebase(self.REVIVED, "--resolved", expected, "--onto", self.NEW_SPRINT)

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("link", result.stderr)
        self.assertEqual(self.remote_refs()[f"refs/heads/{self.REVIVED}"], old)
        self.assertEqual(self.pushed(), [])

    # --- a ticket of a patch sprint, on a <type>/<slug> branch into dev (#617) -----------

    PATCH = "fix/release-milestones-from-file"

    def patch_sprint_issue(self, number, state="open"):
        """A sprint issue without a **Sprint branch**: line: a patch sprint."""
        return {"number": number, "labels": [{"name": "sprint"}], "state": state,
                "repository_url": "https://api.github.com/repos/acme/app",
                "body": "**Goal**: ship the patch\n"}

    def patch_ticket(self, linked=True, state="open", repo="acme/app", commits=1):
        """A patch sprint ticket branch from dev, pushed; its issue #701 is under #700."""
        self.git("switch", "-c", self.PATCH, "dev")
        for index in range(commits):
            tip = self.commit(f"patch{index}.txt", f"patch {index}\n")
        self.git("push", "-u", "origin", self.PATCH)
        self.git("switch", SPRINT)
        ticket = self.ticket_issue(701, self.PATCH, state=state, repo=repo)
        self.issues(sprints=[self.sprint_issue(10, SPRINT), self.patch_sprint_issue(700)],
                    subs={"10": [self.ticket_issue(11, TICKET)],
                          "700": [ticket] if linked else []})
        return tip

    def test_a_patch_sprint_ticket_is_rebased_onto_dev(self):
        old = self.patch_ticket()
        dev_tip = self.advance_sprint(name="dev.txt", sprint="dev")
        sprint_tip = self.advance_sprint()

        result = self.rebase(self.PATCH)

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        new = self.remote_refs()[f"refs/heads/{self.PATCH}"]
        self.assertNotEqual(new, old)
        self.assertTrue(self.is_ancestor(dev_tip, new, cwd=self.remote))
        self.assertFalse(self.is_ancestor(sprint_tip, new, cwd=self.remote))
        self.assertIn(f"--force-with-lease={self.PATCH}:{old}", result.stdout)
        self.assertEqual(self.pushed(), [f"refs/heads/{self.PATCH}"])
        self.assertIn("#701", result.stdout)
        self.assertIn("#700", result.stdout)
        self.assertEqual(self.git("branch", "--show-current"), SPRINT)

    def test_onto_overrides_the_base_of_a_patch_sprint_ticket(self):
        self.patch_ticket()
        sprint_tip = self.advance_sprint()

        result = self.rebase(self.PATCH, "--onto", f"origin/{SPRINT}")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(self.is_ancestor(sprint_tip, self.remote_refs()[f"refs/heads/{self.PATCH}"],
                                         cwd=self.remote))

    def test_onto_main_or_a_missing_branch_is_refused_for_a_patch_sprint_ticket(self):
        old = self.patch_ticket()
        for onto, word in (("main", "neither dev nor a sprint branch"),
                           ("proto/demo", "neither dev nor a sprint branch"),
                           ("feat/sprint-9-gone", "does not exist")):
            with self.subTest(onto=onto):
                result = self.rebase(self.PATCH, "--onto", onto)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn(word, result.stderr)
        self.assertEqual(self.remote_refs()[f"refs/heads/{self.PATCH}"], old)
        self.assertEqual(self.pushed(), [])

    def test_a_patch_sprint_ticket_rewrite_keeps_the_proofs(self):
        reviewed = self.patch_ticket(commits=2)
        self.advance_sprint(name="dev.txt", sprint="dev")
        self.git("switch", self.PATCH)
        self.git("reset", "--soft", "origin/dev~1")
        self.git("commit", "-m", "fix(scripts): read the milestones from a file")
        new = self.git("rev-parse", "HEAD")

        result = self.rebase(self.PATCH, "--rewrite", "--reviewed", reviewed)

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.remote_refs()[f"refs/heads/{self.PATCH}"], new)
        self.assertIn(f"--force-with-lease={self.PATCH}:{reviewed}", result.stdout)
        self.assertIn("carries over", result.stdout)

    def test_a_patch_sprint_ticket_rewrite_with_another_tree_is_refused(self):
        reviewed = self.patch_ticket(commits=2)
        self.git("switch", self.PATCH)
        self.git("reset", "--soft", "origin/dev")
        (self.repo / "patch0.txt").write_text("changed\n")
        self.git("add", "patch0.txt")
        self.git("commit", "-m", "fix(scripts): read the milestones from a file")

        result = self.rebase(self.PATCH, "--rewrite", "--reviewed", reviewed)

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("patch0.txt", result.stderr)
        self.assertEqual(self.remote_refs()[f"refs/heads/{self.PATCH}"], reviewed)
        self.assertEqual(self.pushed(), [])

    def test_a_type_slug_branch_no_patch_sprint_ticket_names_is_refused(self):
        cases = {
            "unlinked": ({"linked": False}, "no sub-issue of the open patch sprint issue #700"),
            "closed": ({"state": "closed"}, "#701 is closed"),
            "elsewhere": ({"repo": "acme/other"}, "another repository"),
        }
        for name, (options, words) in cases.items():
            with self.subTest(case=name):
                self.setUp()
                old = self.patch_ticket(**options)
                result = self.rebase(self.PATCH)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn(f"{self.PATCH} is not a ticket branch", result.stderr)
                self.assertIn(words, result.stderr)
                self.assertIn("<type>/ticket-<N>.<M>-<slug>", result.stderr)
                self.assertIn("<type>/<slug>", result.stderr)
                self.assertEqual(self.remote_refs()[f"refs/heads/{self.PATCH}"], old)
                self.assertEqual(self.pushed(), [])

    def test_a_branch_line_below_the_first_line_does_not_link_a_patch_ticket(self):
        """sprint_issues.py reads only the first line of a ticket body; so does the rebase."""
        old = self.patch_ticket(linked=False)
        ticket = self.ticket_issue(701, self.PATCH)
        ticket["body"] = f"## Problem\n\n**Ticket branch**: `{self.PATCH}`\n"
        self.issues(sprints=[self.sprint_issue(10, SPRINT), self.patch_sprint_issue(700)],
                    subs={"10": [self.ticket_issue(11, TICKET)], "700": [ticket]})

        result = self.rebase(self.PATCH)

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(self.remote_refs()[f"refs/heads/{self.PATCH}"], old)
        self.assertEqual(self.pushed(), [])

    def test_a_branch_line_below_the_first_line_does_not_revive_a_ticket(self):
        old = self.revived_ticket(linked=False)
        self.advance_sprint(name="new.txt", sprint=self.NEW_SPRINT)
        ticket = self.ticket_issue(335, self.REVIVED)
        ticket["body"] = f"## Problem\n\n**Ticket branch**: `{self.REVIVED}`\n"
        self.issues(sprints=[self.sprint_issue(340, self.NEW_SPRINT)], subs={"340": [ticket]})

        result = self.rebase(self.REVIVED, "--onto", self.NEW_SPRINT)

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(self.remote_refs()[f"refs/heads/{self.REVIVED}"], old)
        self.assertEqual(self.pushed(), [])

    def test_a_ticket_under_a_sprint_with_a_branch_is_not_a_patch_ticket(self):
        old = self.patch_ticket(linked=False)
        self.issues(sprints=[self.sprint_issue(10, SPRINT)],
                    subs={"10": [self.ticket_issue(701, self.PATCH)]})

        for args in ((), ("--resolved", old), ("--rewrite", "--reviewed", old)):
            with self.subTest(args=args):
                result = self.rebase(self.PATCH, *args)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn("no open patch sprint issue", result.stderr)
        self.assertEqual(self.pushed(), [])

    def test_unreadable_issues_refuse_a_patch_sprint_ticket(self):
        old = self.patch_ticket()
        self.issues(unreadable=True)

        result = self.rebase(self.PATCH)

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("could not be read", result.stderr)
        self.assertEqual(self.remote_refs()[f"refs/heads/{self.PATCH}"], old)

    def test_every_refusal_of_a_branch_lists_both_shapes(self):
        self.ticket()
        for branch in ("main", "dev", SPRINT, "proto/demo", "docs/sprint-1-changelog",
                       "hotfix/0.22.1-notes-link", "hotfix/0.26.45.1-notes",
                       "chore/hotfix-0.22.1-into-dev", "worktree-agent-abc"):
            for args in ((), ("--rewrite", "--reviewed", "0" * 40)):
                with self.subTest(branch=branch, args=args):
                    result = self.rebase(branch, *args)
                    self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                    self.assertIn("<type>/ticket-<N>.<M>-<slug>", result.stderr)
                    self.assertIn("<type>/<slug>", result.stderr)
                    self.assertIn("patch sprint", result.stderr)
        self.assertEqual(self.gh_calls(), [])


class PatchSprintRebaseDocsTest(unittest.TestCase):
    """The skills say which helper works on which branch shape (#617)."""

    def test_the_pressing_issue_protocol_names_the_rebase_helper(self):
        text = skill_text("git-orchestration")
        item = next((line for line in text.splitlines()
                     if "Rebase/sync active sprint branches with `dev`" in line), None)
        self.assertIsNotNone(item, "no rebase step in the Pressing Issue Protocol")
        for words in ("rebase_ticket.py", "<type>/<pressing-issue>", "patch sprint",
                      "**Ticket branch**:", "origin/dev"):
            with self.subTest(words=words):
                self.assertIn(words, item)

    def test_agent_delivery_says_which_helper_takes_which_branch(self):
        text = skill_text("agent-delivery")
        item = next((line for line in text.splitlines()
                     if line.startswith("- **Which branch shapes the helpers take.**")), None)
        self.assertIsNotNone(item, "no branch-shape item in agent-delivery")
        for words in ("scripts/lib/branches.py", "<type>/ticket-<N>.<M>-<slug>",
                      "<type>/<slug>", "rebase_ticket.py", "sprint_issues.py",
                      "agent_merge.py", "agents_clean.py", "hotfix/X.Y.Z-<slug>", "origin/dev"):
            with self.subTest(words=words):
                self.assertIn(words, item)


class LeadRebaseDocsTest(unittest.TestCase):
    """AC3 of #963: the Lead runs a conflict-free rebase itself, an Implementer a conflict."""

    def line(self, text, start):
        lines = [line for line in text.splitlines() if line.startswith(start)]
        self.assertEqual(len(lines), 1, f"{len(lines)} lines start with {start!r}")
        return lines[0]

    def assert_words(self, line, words):
        for word in words:
            with self.subTest(word=word):
                self.assertIn(word, line)

    def test_section_11_lets_the_lead_rebase_and_cites_the_merge_queue(self):
        # Section 7, step 5, moved its merge rules to Section 11 (#1673).
        step = self.line(skill_text("agent-delivery"), "**Rebasing a refused PR.**")
        self.assert_words(step, ("conflict-free", "the Lead runs `python3 scripts/rebase_ticket.py "
                                 "<branch>` itself", "exit 3", "Implementer"))
        # The merge test and the merge queue are a paragraph of their own (#1848), which keeps
        # the rebase paragraph within the held paragraph length.
        merge = self.line(skill_text("agent-delivery"), "**Testing the merge instead**")
        self.assert_words(merge, ("merge queue", "template ADR 0007"))

    def test_section_11_has_the_lead_replace_stale_red_commits(self):
        # #1848 AC5: the Lead acts on the helper's red-commit lines before any review.
        step = self.line(skill_text("agent-delivery"), "**Rebasing a refused PR.**")
        self.assert_words(step, ("`Red commit:` line", "`no match`", "After a rebase the Lead "
                                 "reads the helper's red-commit lines and has the body's stale "
                                 "SHAs replaced before asking for a review"))
        self.assertIn("Section 11", self.line(skill_text("agent-delivery"),
                                              "5. **The Lead integrates**"))

    def test_section_8_makes_a_conflict_free_rebase_the_leads(self):
        item = self.line(skill_text("agent-delivery"), "- **A conflict-free rebase is the Lead's.**")
        self.assert_words(item, ("no session", "exit 3", "Implementer", "Patch: identical",
                                 "Section 11, Rebasing a refused PR"))

    @unittest.skipUnless((REPO_ROOT / ".github" / "workflows" / "template-ci.yml").exists(),
                         "not the template repository: a project may edit CLAUDE.md")
    def test_the_claude_adapter_sends_only_a_conflict_to_an_agent(self):
        # The line moved with the Lead's procedure to the Lead's file (#1855).
        text = (REPO_ROOT / ".claude" / "commands" / "lead.md").read_text(encoding="utf-8")
        item = self.line(text, "- **Sessions per unit of work**")
        self.assert_words(item, ("conflict-free rebase", "exit 3"))


class ReviveParkedTicketDocsTest(unittest.TestCase):
    """The agent-delivery skill says how to revive a parked ticket in a later sprint (#461)."""

    def test_agent_delivery_says_how_to_revive_a_parked_ticket(self):
        text = skill_text("agent-delivery")
        item = next((line for line in text.splitlines()
                     if line.startswith("- **Reviving a parked ticket in a later sprint.**")),
                    None)
        self.assertIsNotNone(item, "no 'Reviving a parked ticket' item in agent-delivery")
        for words in ("scripts/sprint_issues.py <sprint-issue> <ticket-issue> --move --apply",
                      "**Ticket branch**:", "gh pr edit <n> --base <new sprint branch>",
                      "replacement PR", "rebase_ticket.py <branch> --onto <new sprint branch>",
                      "maintainer"):
            with self.subTest(words=words):
                self.assertIn(words, item)


class SharedBranchNamesTest(unittest.TestCase):
    """The merge helper, the cleaner, and the rebaser read branch names from one module."""

    def test_scripts_use_the_shared_branch_patterns(self):
        sys.path.insert(0, str(SCRIPTS))
        from lib import branches
        scripts = {}
        for name in ("agent_merge", "agents_clean", "rebase_ticket"):
            # `re` caches compiled patterns: without a purge, a copy of the same pattern would
            # be the same object as the shared one.
            re.purge()
            scripts[name] = load(f"{name}_under_test", SCRIPTS / f"{name}.py")
        for script, module in scripts.items():
            for name in ("ticket_kind", "SPRINT_BRANCH"):
                with self.subTest(script=script, name=name):
                    self.assertIs(getattr(module, name), getattr(branches, name))

    def test_four_helpers_share_one_ticket_branch_definition(self):
        # #617: the rebaser, the sprint helper, the merge helper and the cleaner agreed on no
        # definition of a ticket branch; each now reads `ticket_kind` from lib/branches.py and
        # compiles no ticket pattern of its own.
        sys.path.insert(0, str(SCRIPTS))
        from lib import branches
        for name in ("rebase_ticket", "sprint_issues", "agent_merge", "agents_clean"):
            with self.subTest(script=name):
                re.purge()
                module = load(f"{name}_shared_under_test", SCRIPTS / f"{name}.py")
                self.assertIs(module.ticket_kind, branches.ticket_kind)
                source = (SCRIPTS / f"{name}.py").read_text()
                own = [line for line in source.splitlines()
                       if "re.compile(" in line and "ticket-" in line]
                self.assertEqual(own, [])
                self.assertNotIn("PATCH_NAME", source)
                self.assertNotIn("TICKET_BRANCH.match", source)

    def test_ticket_pattern(self):
        sys.path.insert(0, str(SCRIPTS))
        from lib import branches
        for name in ("feat/ticket-6.3-rebase", "ci/ticket-12a.4-x", "fix/ticket-1.10-y",
                     "feat/ticket-36.1b-x", "feat/ticket-36.1-x", "ci/ticket-2b.3c-x"):
            self.assertTrue(branches.TICKET_BRANCH.match(name), name)
        for name in ("feat/sprint-6-merge", "dev", "main", "ticket-1.1-x", "feat/ticket-1-x",
                     "feat/ticket-36.1bc-x", "feat/ticket-36.1B-x", "feat/split-36.1b-x"):
            self.assertFalse(branches.TICKET_BRANCH.match(name), name)
        self.assertEqual(branches.sprint_prefix("ci/ticket-12a.4-x"), "feat/sprint-12a-")
        self.assertIsNone(branches.sprint_prefix("feat/sprint-6-merge"))

    def test_a_split_ticket_finds_its_sprint(self):
        # The second branch of a ticket split by the size cap: 36.1, then 36.1b (#487).
        sys.path.insert(0, str(SCRIPTS))
        from lib import branches
        cases = {"feat/ticket-36.1b-x": "feat/sprint-36-", "feat/ticket-36.1-x": "feat/sprint-36-",
                 "ci/ticket-2b.3c-x": "feat/sprint-2b-", "feat/split-36.1b-x": None,
                 "feat/ticket-36.1bc-x": None}
        for name, prefix in cases.items():
            with self.subTest(name=name):
                self.assertEqual(branches.sprint_prefix(name), prefix)
        self.assertEqual(branches.TICKET_SPRINT_ID.match("ci/ticket-2b.3c-x").group(1), "2b")


# What scripts/agent_launch.py changes in a launched role's environment: the three role
# variables, the agent identity (GH_CONFIG_DIR and the git author and committer, #1088) without
# the caller's GitHub tokens, no BASH_ENV or ENV, and the runtime's GIT_EDITOR=false (#1089).
LAUNCHED_SET = {
    "AGENT_ROLE": "reviewer", "AGENT_LAUNCH_ID": "0123456789abcdef",
    "AGENTS_HOOK_ROOT": str(REPO_ROOT), "GIT_EDITOR": "false",
    "GIT_AUTHOR_NAME": "Launched", "GIT_AUTHOR_EMAIL": "launched@example.com",
    "GIT_COMMITTER_NAME": "Launched", "GIT_COMMITTER_EMAIL": "launched@example.com",
}
LAUNCHED_REMOVED = ("GH_TOKEN", "GITHUB_TOKEN", "GH_ENTERPRISE_TOKEN",
                    "GITHUB_ENTERPRISE_TOKEN", "BASH_ENV", "ENV")
# Set in the child run below, so that run does not start another.
LAUNCHED_RUN = "POLICY_TESTS_LAUNCHED_RUN"


# It re-runs this whole module in a child process: the slow tier (#1615).
@slow
@unittest.skipIf(os.environ.get(LAUNCHED_RUN), "the launched-environment run itself")
class LaunchedEnvironmentTest(unittest.TestCase):
    """This module passes inside a role the launcher started as it does outside (#1094)."""

    def test_the_module_passes_in_a_launched_roles_environment(self):
        with tempfile.TemporaryDirectory() as gh_config:
            env = {k: v for k, v in os.environ.items() if k not in LAUNCHED_REMOVED}
            env.update(LAUNCHED_SET, GH_CONFIG_DIR=gh_config, **{LAUNCHED_RUN: "1"})
            result = subprocess.run(
                [sys.executable, "-m", "unittest", Path(__file__).stem],
                cwd=Path(__file__).parent, env=env, capture_output=True, text=True,
                timeout=170)
        self.assertEqual(result.returncode, 0, result.stderr[-4000:])


if __name__ == "__main__":
    unittest.main()
