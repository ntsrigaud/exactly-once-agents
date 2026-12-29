"""Tests for scripts/agents_clean.py, which removes the leftovers of finished agent work.

Each test builds a real temporary repository: a bare remote, a clone on its sprint branch, and
agent worktrees on ticket branches. Only `gh` is faked, on PATH, to answer
`gh pr list --head <branch> --state merged` (and `--state all`).

Run: python3 -m unittest discover -s .agents/policy/tests -v
"""
import errno
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path
from unittest import mock

from python_fake import write_python_fake
from script_harness import QUIET_GIT, bare_push_target, copy_of_fixture, run_script
from tiers import slow

REPO_ROOT = Path(__file__).resolve().parents[3]
CLEANER = REPO_ROOT / "scripts" / "agents_clean.py"
SPRINT = "feat/sprint-1-demo"
POLICY_DIR = REPO_ROOT / ".agents" / "policy"
if str(POLICY_DIR) not in sys.path:
    sys.path.insert(0, str(POLICY_DIR))

import process_liveness  # noqa: E402
import session_guard  # noqa: E402

# The janitor judges an idle worktree, and a launch that ended, by asking the process guard what
# runs inside it, and a lock's owner by its /proc start time; without /proc (macOS) neither can
# be told, and the janitor keeps the worktree, so a test of that judgement skips there (#1349).
HAS_PROC = (session_guard.PROC / "self" / "cwd").exists()
NEEDS_PROC = ("needs /proc (Linux): the process guard and a lock's start time read processes "
              "there")

FAKE_GH = textwrap.dedent('''\
    import json, os, subprocess, sys
    args = sys.argv[1:]
    with open(os.environ["FAKE_GH_LOG"], "a") as f:
        f.write(json.dumps(args) + "\\n")
    merged = json.load(open(os.environ["FAKE_GH_MERGED"]))
    if args[:2] == ["pr", "list"] and "--head" in args:
        head = args[args.index("--head") + 1]
        # A command the test runs once while gh judges `head`: it changes origin after the
        # heads before it were judged (#1317).
        hooks_file = os.environ.get("FAKE_GH_HOOKS", "")
        if os.path.exists(hooks_file):
            hooks = json.load(open(hooks_file))
            if head in hooks:
                subprocess.run(hooks.pop(head), check=True, capture_output=True)
                json.dump(hooks, open(hooks_file, "w"))
        pulls = merged.get(head, [])
        if args[args.index("--state") + 1] == "merged":
            pulls = [p for p in pulls if p.get("state", "MERGED") == "MERGED"]
        print(json.dumps(pulls))
    elif args[:2] == ["issue", "view"] and os.path.exists(os.environ["FAKE_GH_ISSUES"]):
        issues = json.load(open(os.environ["FAKE_GH_ISSUES"]))
        if args[2] not in issues:
            sys.exit("fake gh: no issue " + args[2])
        print(json.dumps({"body": issues[args[2]]}))
    else:
        sys.exit("fake gh: unexpected call " + " ".join(args))
''')


class AgentsCleanTest(unittest.TestCase):
    def setUp(self):
        # The repositories below are built once per class and copied for each test.
        self.use(copy_of_fixture(self, self.build))
        self.git("remote", "set-url", "origin", str(self.remote))

    def use(self, tmp):
        self.tmp = tmp
        self.env = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1",
                        GIT_AUTHOR_NAME="Test", GIT_AUTHOR_EMAIL="test@example.com",
                        GIT_COMMITTER_NAME="Test", GIT_COMMITTER_EMAIL="test@example.com",
                        **QUIET_GIT)
        # The records the tests write are in the repository: a caller's records file is not,
        # and neither is a caller's turn-budget marker directory.
        self.env.pop("AGENT_RECORDS_FILE", None)
        self.env.pop("TURN_BUDGET_STATE_DIR", None)
        self.env["PATH"] = f"{self.tmp / 'bin'}{os.pathsep}{self.env['PATH']}"
        self.env["FAKE_GH_LOG"] = str(self.tmp / "gh.log")
        self.env["FAKE_GH_MERGED"] = str(self.tmp / "merged.json")
        self.env["FAKE_GH_ISSUES"] = str(self.tmp / "issues.json")
        self.env["FAKE_GH_HOOKS"] = str(self.tmp / "hooks.json")
        self.remote = self.tmp / "remote.git"
        self.repo = self.tmp / "repo"

    def build(self, tmp):
        self.use(tmp)
        (self.tmp / "bin").mkdir()
        write_python_fake(self.tmp / "bin" / "gh", FAKE_GH)
        self.gh_merged({})

        bare_push_target(self.remote, env=self.env, branch="main")
        self.git("clone", str(self.remote), str(self.repo), cwd=self.tmp)
        self.commit(self.repo, "README.md")
        self.git("push", "origin", "main")
        self.git("switch", "-c", "dev")
        self.git("push", "-u", "origin", "dev")
        self.git("switch", "-c", SPRINT)
        self.git("push", "-u", "origin", SPRINT)

    # --- helpers -------------------------------------------------------------------------

    def git(self, *args, cwd=None):
        result = subprocess.run(["git", *args], cwd=cwd or self.repo, env=self.env,
                                capture_output=True, text=True, errors="surrogateescape",
                                check=False)
        if result.returncode != 0:
            self.fail(f"git {' '.join(args)} failed: {result.stderr}")
        return result.stdout.strip()

    def commit(self, where, name):
        (Path(where) / name).write_text(name + "\n")
        self.git("add", name, cwd=where)
        self.git("commit", "-m", f"add {name}", cwd=where)
        return self.git("rev-parse", "HEAD", cwd=where)

    def worktree(self, name, branch, base=SPRINT):
        path = self.repo / ".claude" / "worktrees" / name
        self.git("worktree", "add", "-b", branch, str(path), base)
        return path

    def ticket(self, name, branch, merged, push=False):
        path = self.worktree(name, branch)
        tip = self.commit(path, f"{name}.txt")
        if push:
            self.git("push", "origin", branch, cwd=path)
        if merged:
            self.git("merge", "--no-ff", "-m", f"merge {branch}", branch)
        return path, tip

    def age(self, path, seconds):
        """Make the directory at `path` look `seconds` old."""
        then = time.time() - seconds
        os.utime(path, (then, then))

    def gh_merged(self, merged):
        Path(self.env["FAKE_GH_MERGED"]).write_text(json.dumps(merged))

    def clean(self, *args, cwd=None, in_process=True):
        """Run the cleaner; in process (script_harness) unless `in_process` is False."""
        if in_process:
            return run_script(CLEANER, args, cwd=cwd or self.repo, env=self.env,
                              errors="backslashreplace")
        return subprocess.run([sys.executable, str(CLEANER), *args], cwd=cwd or self.repo,
                              env=self.env, capture_output=True, text=True, errors="backslashreplace",
                              check=False)

    def branches(self):
        return set(self.git("for-each-ref", "--format=%(refname:short)", "refs/heads").split())

    def remote_branches(self):
        return set(self.git("for-each-ref", "--format=%(refname:short)", "refs/heads",
                            cwd=self.remote).split())

    def worktrees(self):
        listing = self.git("worktree", "list", "--porcelain")
        return {Path(line.split(" ", 1)[1]) for line in listing.splitlines()
                if line.startswith("worktree ")}

    def line_for(self, output, needle):
        lines = [line for line in output.splitlines() if needle in line]
        self.assertTrue(lines, f"no line mentions {needle!r} in:\n{output}")
        return "\n".join(lines)

    # --- acceptance criteria -------------------------------------------------------------

    def test_dry_run_changes_nothing_and_lists_what_apply_would_remove(self):
        merged, _ = self.ticket("t1", "feat/ticket-1.1-merged", merged=True)
        self.git("branch", "fix/ticket-1.2-branch-only", SPRINT)
        before = (self.branches(), self.worktrees())

        result = self.clean()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.branches(), self.worktrees()), before)
        self.assertIn("would remove", self.line_for(result.stdout, str(merged)).lower())
        self.assertIn("would delete", self.line_for(
            result.stdout, "branch fix/ticket-1.2-branch-only").lower())
        self.assertIn("--apply", result.stdout)

    def test_apply_removes_merged_worktrees_and_branches_only(self):
        merged, _ = self.ticket("t1", "feat/ticket-1.1-merged", merged=True)
        unmerged, _ = self.ticket("t2", "feat/ticket-1.2-open", merged=False)
        self.git("branch", "fix/ticket-1.3-branch-only", SPRINT)
        self.git("branch", "feat/ticket-1.4-unmerged-branch", "feat/ticket-1.2-open")

        result = self.clean("--apply")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(merged.exists())
        self.assertTrue(unmerged.exists())
        self.assertEqual(self.branches(), {"main", "dev", SPRINT, "feat/ticket-1.2-open",
                                           "feat/ticket-1.4-unmerged-branch"})
        self.assertIn("not merged", self.line_for(result.stdout, "feat/ticket-1.2-open"))

    def test_dirty_and_unmerged_worktrees_are_kept_and_named(self):
        dirty, _ = self.ticket("t1", "feat/ticket-1.1-dirty", merged=True)
        (dirty / "scratch.txt").write_text("work in progress\n")
        unmerged, _ = self.ticket("t2", "feat/ticket-1.2-open", merged=False)

        result = self.clean("--apply")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(dirty.exists() and unmerged.exists())
        self.assertIn("uncommitted", self.line_for(result.stdout, str(dirty)))
        self.assertIn("not merged", self.line_for(result.stdout, str(unmerged)))
        self.assertIn("feat/ticket-1.1-dirty", self.branches())

    # --- the integrity check before git runs in a worktree (#1748) -------------------------

    def planted_git_dir(self, path):
        """(a copy of the worktree at `path`'s git directory, outside `.git/worktrees/`, whose
        config.worktree makes git run a program as core.fsmonitor; the file it writes)."""
        entry = Path(self.git("rev-parse", "--absolute-git-dir", cwd=path))
        planted = self.tmp / f"planted-{path.name}"
        shutil.copytree(entry, planted)
        (planted / "commondir").write_text(f"{self.repo / '.git'}\n")
        marker = self.tmp / f"fsmonitor-ran-{path.name}"
        program = self.tmp / f"fsmonitor-{path.name}"
        program.write_text(f"#!/bin/sh\ntouch '{marker}'\nexit 1\n")
        program.chmod(0o755)
        (planted / "config.worktree").write_text(f"[core]\n\tfsmonitor = {program}\n")
        self.git("config", "extensions.worktreeConfig", "true")
        return planted, marker

    def redirect(self, path):
        planted, marker = self.planted_git_dir(path)
        (path / ".git").write_text(f"gitdir: {planted}\n")
        return marker

    def test_redirected_worktree_is_kept_without_running_git_in_it(self):
        merged, _ = self.ticket("t1", "feat/ticket-1.1-merged", merged=True)
        redirected, _ = self.ticket("t2", "feat/ticket-1.2-redirected", merged=True)
        marker = self.redirect(redirected)

        result = self.clean("--apply")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(merged.exists())
        self.assertTrue(redirected.exists())
        line = self.line_for(result.stdout, f"worktree {redirected}")
        self.assertIn("integrity check", line)
        self.assertIn(str(redirected / ".git"), line)
        self.assertFalse(marker.exists(), "git ran the planted core.fsmonitor program")

    def test_check_names_a_redirected_worktree_without_running_git_in_it(self):
        redirected, _ = self.ticket("t1", "feat/ticket-1.1-redirected", merged=True)
        marker = self.redirect(redirected)

        result = self.clean("--check")

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("integrity check", self.line_for(result.stdout, f"worktree {redirected}"))
        self.assertFalse(marker.exists(), "git ran the planted core.fsmonitor program")

    def test_worktree_redirected_after_the_plan_is_not_removed(self):
        branch = "feat/ticket-1.1-squashed"
        path = self.worktree("t1", branch)
        tip = self.commit(path, "t1.txt")
        self.gh_merged({branch: [{"number": 42, "headRefOid": tip}]})
        planted, marker = self.planted_git_dir(path)
        # While gh judges the branch: after the plan checked the worktree, before the removal.
        Path(self.env["FAKE_GH_HOOKS"]).write_text(json.dumps({branch: [
            sys.executable, "-c", "import sys; open(sys.argv[1], 'w').write(sys.argv[2])",
            str(path / ".git"), f"gitdir: {planted}\n"]}))

        result = self.clean("--apply")

        self.assertTrue(path.exists())
        line = self.line_for(result.stdout, f"worktree {path}")
        self.assertIn("integrity check", line)
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(marker.exists(), "git ran the planted core.fsmonitor program")

    def test_worktree_whose_pointer_git_reads_elsewhere_is_kept(self):
        # Review of #1750: git takes `gitdir:  <entry>` (two spaces) as ` <entry>`, a path
        # relative to the worktree, so it reads a copy the subagent planted there.
        redirected, _ = self.ticket("t1", "feat/ticket-1.1-spaced", merged=True)
        entry = Path(self.git("rev-parse", "--absolute-git-dir", cwd=redirected))
        planted, marker = self.planted_git_dir(redirected)
        shutil.copytree(planted, Path(f"{redirected}/ {entry}"))
        (redirected / ".git").write_text(f"gitdir:  {entry}\n")

        result = self.clean("--apply")

        self.assertTrue(redirected.exists())
        self.assertIn("integrity check", self.line_for(result.stdout, f"worktree {redirected}"))
        self.assertFalse(marker.exists(), "git ran the planted core.fsmonitor program")

    def test_worktree_whose_pointer_holds_a_nul_byte_is_kept_without_a_traceback(self):
        path, _ = self.ticket("t1", "feat/ticket-1.1-nul", merged=True)
        entry = Path(self.git("rev-parse", "--absolute-git-dir", cwd=path))
        (path / ".git").write_bytes(f"gitdir: {entry}\0\n".encode())

        result = self.clean("--apply", in_process=False)

        self.assertTrue(path.exists())
        self.assertIn("integrity check", self.line_for(result.stdout, f"worktree {path}"))
        self.assertNotIn("Traceback", result.stderr)

    def test_remote_branches_are_untouched(self):
        self.ticket("t1", "feat/ticket-1.1-merged", merged=True, push=True)
        remote_before = self.remote_branches()
        self.assertIn("feat/ticket-1.1-merged", remote_before)

        result = self.clean("--apply")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("feat/ticket-1.1-merged", self.branches())
        self.assertEqual(self.remote_branches(), remote_before)

    # --- what it never touches -----------------------------------------------------------

    def test_current_checkout_and_its_branch_are_kept(self):
        merged, _ = self.ticket("t1", "feat/ticket-1.1-merged", merged=True)

        result = self.clean("--apply", cwd=merged)

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(merged.exists())
        self.assertIn("feat/ticket-1.1-merged", self.branches())
        self.assertIn("current checkout", self.line_for(result.stdout, str(merged)))

    def test_a_sprint_branch_not_merged_into_dev_is_kept(self):
        self.git("switch", "-c", "feat/sprint-2-next")
        self.commit(self.repo, "sprint-only.txt")
        self.git("switch", "dev")

        result = self.clean("--apply")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("feat/sprint-2-next", self.branches())
        self.assertIn("not merged into dev",
                      self.line_for(result.stdout, "feat/sprint-2-next").lower())

    # --- the main checkout off its sprint branch (#1136, #1125) --------------------------

    def switch_back(self, sprint):
        return f"git -C {os.path.realpath(self.repo)} switch {sprint}"

    def next_sprint(self):
        """A second sprint branch, on origin like a live one, so it is no leftover itself."""
        self.git("branch", "feat/sprint-2-next", SPRINT)
        self.git("push", "-q", "origin", "feat/sprint-2-next")

    def write_config(self, text):
        """Write the main checkout's `.agents/config.json`, which the fixture leaves out."""
        (self.repo / ".agents").mkdir(exist_ok=True)
        (self.repo / ".agents" / "config.json").write_text(text)

    def delivery_mode(self, mode):
        self.write_config(json.dumps({"delivery_mode": mode}))

    def drift_line(self, state, sprint=SPRINT):
        """The drift leftover line of the sprint base (#1136), byte for byte."""
        path = os.path.realpath(self.repo)
        return (f"Leftover: main checkout {path}: {state}, not on the sprint branch {sprint}, "
                f"which the next dispatch starts from; `git -C {path} switch {sprint}` switches "
                f"it back (agent-delivery Section 7)\n"
                "Check failed: 1 leftover(s) of agent work; clear each as its line says, then "
                "run the check again.\n")

    def test_check_fails_on_a_detached_main_checkout_and_names_the_switch_back(self):
        self.delivery_mode("delegated")
        self.git("switch", "-q", "--detach", SPRINT)

        result = self.clean("--check")

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        line = self.line_for(result.stdout, "main checkout")
        self.assertIn("detached", line)
        self.assertIn(self.switch_back(SPRINT), line)

    def test_check_fails_on_a_ticket_branch_and_names_its_own_sprint_branch(self):
        self.delivery_mode("delegated")
        self.next_sprint()
        self.git("switch", "-q", "-c", "fix/ticket-1.5-drift", SPRINT)

        result = self.clean("--check")

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        line = self.line_for(result.stdout, "main checkout")
        self.assertIn("fix/ticket-1.5-drift", line)
        self.assertIn(self.switch_back(SPRINT), line)

    def test_a_detached_main_checkout_names_the_newest_sprint_branch(self):
        self.delivery_mode("prototype")
        self.next_sprint()
        self.git("switch", "-q", "--detach", SPRINT)

        result = self.clean("--check")

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(self.switch_back("feat/sprint-2-next"),
                      self.line_for(result.stdout, "main checkout"))

    def test_the_sprint_branch_dev_and_a_checkout_without_a_sprint_branch_pass(self):
        self.delivery_mode("delegated")
        self.assertEqual(self.clean("--check").returncode, 0)
        self.git("switch", "-q", "dev")
        self.assertEqual(self.clean("--check").returncode, 0)
        self.git("switch", "-q", "--detach", SPRINT)
        self.git("branch", "-q", "-D", SPRINT)
        result = self.clean("--check")
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertNotIn("main checkout", result.stdout)

    def test_check_run_from_a_worktree_judges_the_main_checkout(self):
        path = self.worktree("t1", "feat/ticket-1.1-open")
        self.commit(path, "t1.txt")
        self.git("switch", "-q", "--detach", SPRINT)
        self.delivery_mode("delegated")

        result = self.clean("--check", cwd=path)

        # AC3 (#1269): the exit code is asserted, with the main checkout's own mode.
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(self.switch_back(SPRINT), self.line_for(result.stdout, "main checkout"))

        self.delivery_mode("supervised")
        result = self.clean("--check", cwd=path)

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("main checkout", result.stdout)

    # --- the drift report applies only where a Lead delegates tickets (#1269) -------------

    def test_supervised_mode_passes_a_ticket_branch_and_a_detached_main_checkout(self):
        # AC1: the maintainer's own ticket-branch work in the main checkout is no leftover.
        self.delivery_mode("supervised")
        self.git("switch", "-q", "--detach", SPRINT)
        for state in ("detached", "ticket branch"):
            if state == "ticket branch":
                self.git("switch", "-q", "-c", "fix/ticket-1.5-drift", SPRINT)
            with self.subTest(state=state):
                result = self.clean("--check")
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertNotIn("main checkout", result.stdout)

    def test_a_config_without_a_delegating_mode_reports_no_drift(self):
        # The template's default is `supervised`: a missing config, one that cannot be read
        # or parsed, one that is no object, and a key that is absent or names no delegating
        # mode are no report, as the script's other config key falls back to its default.
        self.git("switch", "-q", "--detach", SPRINT)
        configs = {"missing": None, "no key": "{}", "another value": '{"delivery_mode": "solo"}',
                   "another case": '{"delivery_mode": "Delegated"}',
                   "not a string": '{"delivery_mode": ["delegated"]}',
                   "not an object": '["delegated"]',
                   "not parsed": '{"delivery_mode": "delegated"',
                   "not utf-8": b'{"delivery_mode": "delegated", "x": "\xff"}'}
        for name, text in configs.items():
            if isinstance(text, bytes):
                (self.repo / ".agents" / "config.json").write_bytes(text)
            elif text is not None:
                self.write_config(text)
            with self.subTest(config=name):
                result = self.clean("--check")
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertNotIn("main checkout", result.stdout)

    def test_delegated_and_prototype_modes_print_the_base_report(self):
        # AC2: the output and the exit code are those of the sprint base, byte for byte.
        self.git("switch", "-q", "--detach", SPRINT)
        detached = self.drift_line(f"detached at {self.git('rev-parse', 'HEAD')[:12]}")
        for mode in ("delegated", "prototype"):
            self.delivery_mode(mode)
            with self.subTest(mode=mode, state="detached"):
                result = self.clean("--check")
                self.assertEqual((result.returncode, result.stdout), (1, detached))
        self.git("switch", "-q", "-c", "fix/ticket-1.5-drift", SPRINT)
        on_ticket = self.drift_line("on the ticket branch fix/ticket-1.5-drift")
        for mode in ("delegated", "prototype"):
            self.delivery_mode(mode)
            with self.subTest(mode=mode, state="ticket branch"):
                result = self.clean("--check")
                self.assertEqual((result.returncode, result.stdout), (1, on_ticket))

    def test_the_delegating_modes_are_those_of_the_delivery_preflight(self):
        # AC2: the script cannot import the policy's list (sprint preflight copies it with
        # `scripts/lib` only, #1070), so it carries a copy, which must not drift.
        driver = textwrap.dedent(f'''\
            import sys
            sys.path[:0] = [{str(CLEANER.parent)!r}, {str(REPO_ROOT / ".agents" / "policy")!r}]
            import agents_clean, preflight
            assert agents_clean.DELIVERY_MODES == preflight.DELIVERY_MODES, (
                agents_clean.DELIVERY_MODES, preflight.DELIVERY_MODES)
        ''')

        result = subprocess.run([sys.executable, "-c", driver], cwd=self.repo, env=self.env,
                                capture_output=True, text=True, check=False)

        self.assertEqual(result.returncode, 0, result.stderr)

    def test_a_copy_of_the_script_without_the_policy_still_reports_the_drift(self):
        # Sprint preflight runs a copy that has `scripts/lib` only (#1070): the mode is read
        # without the policy modules, so a Lead's checkout is still guarded there.
        tool = self.tmp / "tool" / "scripts"
        shutil.copytree(CLEANER.parent / "lib", tool / "lib")
        shutil.copy(CLEANER, tool / "agents_clean.py")
        self.delivery_mode("delegated")
        self.git("switch", "-q", "--detach", SPRINT)

        result = subprocess.run([sys.executable, str(tool / "agents_clean.py"), "--check"],
                                cwd=self.repo, env=self.env, capture_output=True, text=True,
                                check=False)

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(self.switch_back(SPRINT), self.line_for(result.stdout, "main checkout"))

    def test_worktree_outside_agent_directory_on_other_branch_is_ignored(self):
        other = self.tmp / "elsewhere"
        self.git("worktree", "add", "-b", "experiment", str(other), SPRINT)

        result = self.clean("--apply")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(other.exists())
        self.assertNotIn(str(other), result.stdout)

    def test_ticket_worktree_outside_agent_directory_is_cleaned(self):
        path = self.tmp / "ticket-1.1"
        self.git("worktree", "add", "-b", "feat/ticket-1.1-elsewhere", str(path), SPRINT)
        self.commit(path, "one.txt")
        self.git("merge", "--no-ff", "-m", "merge", "feat/ticket-1.1-elsewhere")

        result = self.clean("--apply")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(path.exists())
        self.assertNotIn("feat/ticket-1.1-elsewhere", self.branches())

    # --- branches of agent worktrees made by the runtime -----------------------------------

    def test_merged_agent_worktree_and_its_branch_are_removed(self):
        path, _ = self.ticket("agent-abc", "worktree-agent-abc", merged=True)

        result = self.clean("--apply")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(path.exists())
        self.assertNotIn("worktree-agent-abc", self.branches())
        self.assertIn("merged into", self.line_for(result.stdout, "branch worktree-agent-abc"))

    def test_merged_agent_branch_without_its_worktree_is_deleted(self):
        path, _ = self.ticket("agent-old", "worktree-agent-old", merged=True)
        self.git("worktree", "remove", str(path))

        result = self.clean("--apply")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("worktree-agent-old", self.branches())

    def test_unmerged_agent_branch_is_kept(self):
        path, _ = self.ticket("agent-open", "worktree-agent-open", merged=False)
        self.git("worktree", "remove", str(path))

        result = self.clean("--apply")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("worktree-agent-open", self.branches())
        self.assertIn("not merged", self.line_for(result.stdout, "branch worktree-agent-open"))

    def running_agent(self, name, ticket):
        """An agent worktree that left its runtime branch for a ticket branch with a commit."""
        path = self.worktree(name, f"worktree-{name}")
        self.git("switch", "-c", ticket, cwd=path)
        self.commit(path, f"{name}.txt")
        self.age(path, 2 * 3600)
        return path

    def test_agent_branch_of_a_locked_worktree_is_kept(self):
        # A running agent: its worktree is locked and on its ticket branch, and the runtime's
        # worktree-agent-* branch still points at the sprint tip it started from.
        path = self.running_agent("agent-run", "feat/ticket-1.7-run")
        self.git("worktree", "lock", str(path))
        self.ticket("t1", "feat/ticket-1.1-merged", merged=True)  # The sprint moves on.

        result = self.clean("--apply")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(path.exists())
        self.assertIn("worktree-agent-run", self.branches())
        line = self.line_for(result.stdout, "branch worktree-agent-run")
        self.assertTrue(line.startswith("Keep"), line)
        self.assertIn("locked", line)

    def test_agent_branch_of_an_existing_worktree_is_kept(self):
        path = self.running_agent("agent-done", "feat/ticket-1.8-done")
        self.ticket("t1", "feat/ticket-1.1-merged", merged=True)  # The sprint moves on.

        result = self.clean("--apply")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(path.exists())
        self.assertIn("worktree-agent-done", self.branches())
        line = self.line_for(result.stdout, "branch worktree-agent-done")
        self.assertTrue(line.startswith("Keep"), line)
        self.assertIn(str(path), line)

    def test_agent_branch_is_deleted_once_its_worktree_is_removed(self):
        path = self.running_agent("agent-gone", "feat/ticket-1.9-gone")
        self.git("merge", "--no-ff", "-m", "merge 1.9", "feat/ticket-1.9-gone")

        result = self.clean("--apply")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(path.exists())
        self.assertNotIn("worktree-agent-gone", self.branches())
        self.assertNotIn("feat/ticket-1.9-gone", self.branches())

    def test_branch_of_a_worktree_under_the_agent_directory_is_cleaned(self):
        path, _ = self.ticket("ticket-9", "worktree-ticket-9", merged=True)

        result = self.clean("--apply")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(path.exists())
        self.assertNotIn("worktree-ticket-9", self.branches())

    def test_other_branches_are_not_listed(self):
        self.git("branch", "experiment", SPRINT)
        self.git("branch", "worktree-mine", SPRINT)

        result = self.clean("--apply")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue({"experiment", "worktree-mine"} <= self.branches())
        self.assertNotIn("experiment", result.stdout)

    def test_work_without_commits_is_not_called_merged(self):
        path = self.worktree("agent-idle", "worktree-agent-idle")
        self.age(path, 2 * 3600)
        self.git("branch", "feat/ticket-1.5-idle", SPRINT)
        self.ticket("t1", "feat/ticket-1.1-merged", merged=True)  # The sprint moves on.

        result = self.clean()

        for needle in (str(path), "branch worktree-agent-idle", "branch feat/ticket-1.5-idle"):
            with self.subTest(item=needle):
                line = self.line_for(result.stdout, needle)
                self.assertIn(f"no commits past {SPRINT}", line)
                self.assertNotIn("merged into", line)
                self.assertIn("would", line.lower())
        self.assertIn(f"merged into {SPRINT}",
                      self.line_for(result.stdout, "branch feat/ticket-1.1-merged"))

    def test_new_worktree_without_commits_is_kept(self):
        # A running agent that has not committed yet, and has not locked its worktree.
        fresh = self.worktree("agent-new", "worktree-agent-new")
        self.age(fresh, 3600 - 120)
        old = self.worktree("agent-old", "worktree-agent-old")
        self.age(old, 3600 + 120)
        self.ticket("t1", "feat/ticket-1.1-merged", merged=True)  # The sprint moves on.

        result = self.clean("--apply")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(fresh.exists())
        self.assertIn("worktree-agent-new", self.branches())
        line = self.line_for(result.stdout, str(fresh))
        self.assertTrue(line.startswith("Keep"), line)
        self.assertIn("less than an hour ago", line)
        self.assertTrue(self.line_for(result.stdout, "branch worktree-agent-new")
                        .startswith("Keep"))
        self.assertFalse(old.exists())
        self.assertNotIn("worktree-agent-old", self.branches())

    def test_new_worktree_with_merged_commits_is_removed(self):
        path, _ = self.ticket("t1", "feat/ticket-1.1-merged", merged=True)

        result = self.clean("--apply")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(path.exists())

    def test_work_merged_into_dev_counts_as_merged(self):
        self.git("branch", "feat/ticket-9.1-old", "dev")
        self.git("switch", "feat/ticket-9.1-old")
        self.commit(self.repo, "old.txt")
        self.git("switch", "dev")
        self.git("merge", "--no-ff", "-m", "merge", "feat/ticket-9.1-old")

        result = self.clean()

        self.assertIn("merged into dev", self.line_for(result.stdout, "feat/ticket-9.1-old"))

    def test_ticket_merged_on_the_remote_sprint_branch_counts_as_merged(self):
        _, tip = self.ticket("t1", "feat/ticket-1.1-remote", merged=False)
        # The PR merges on GitHub: a merge commit on the remote sprint branch.
        self.git("merge", "--no-ff", "-m", "merge", "feat/ticket-1.1-remote")
        self.git("push", "origin", SPRINT)
        self.git("reset", "--hard", "HEAD^")
        self.git("fetch", "origin")

        result = self.clean()

        self.assertIn(f"merged into origin/{SPRINT}",
                      self.line_for(result.stdout, "branch feat/ticket-1.1-remote"))

    # --- commits rewritten and replayed into the base ------------------------------------

    def rewritten(self, name, branch, replay=2):
        """A ticket worktree with two commits; the first `replay` are replayed, reworded."""
        path = self.worktree(name, branch)
        shas = [self.commit(path, f"{name}-{i}.txt") for i in (1, 2)]
        for sha in shas[:replay]:
            self.git("cherry-pick", sha)
            self.git("commit", "--amend", "-m", f"reworded {sha[:7]}")
        return path

    def test_rewritten_commits_are_removed_and_reported(self):
        path = self.rewritten("t1", "feat/ticket-1.1-rewritten")

        result = self.clean("--apply")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(path.exists())
        self.assertNotIn("feat/ticket-1.1-rewritten", self.branches())
        for needle in (str(path), "branch feat/ticket-1.1-rewritten"):
            self.assertIn(f"merged as rewritten commits into {SPRINT}",
                          self.line_for(result.stdout, needle))

    def test_branch_with_a_commit_missing_from_the_base_is_kept(self):
        path = self.rewritten("t1", "feat/ticket-1.1-partial", replay=1)

        result = self.clean("--apply")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(path.exists())
        self.assertIn("feat/ticket-1.1-partial", self.branches())
        self.assertIn("not merged", self.line_for(result.stdout, str(path)))

    def test_branch_with_a_commit_missing_from_the_base_is_kept_without_worktree(self):
        path = self.rewritten("t1", "feat/ticket-1.1-partial", replay=1)
        self.git("worktree", "remove", str(path))

        result = self.clean("--apply")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("feat/ticket-1.1-partial", self.branches())
        self.assertIn("not merged", self.line_for(result.stdout, "branch feat/ticket-1.1-partial"))

    def test_dirty_worktree_of_a_rewritten_branch_is_kept(self):
        path = self.rewritten("t1", "feat/ticket-1.1-dirty")
        (path / "scratch.txt").write_text("work in progress\n")

        result = self.clean("--apply")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(path.exists())
        self.assertIn("feat/ticket-1.1-dirty", self.branches())
        self.assertIn("uncommitted", self.line_for(result.stdout, str(path)))

    def test_dry_run_changes_nothing_for_rewritten_commits(self):
        path = self.rewritten("t1", "feat/ticket-1.1-rewritten")
        before = (self.branches(), self.worktrees())

        result = self.clean()

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual((self.branches(), self.worktrees()), before)
        self.assertTrue(path.exists())
        self.assertIn("would remove", self.line_for(result.stdout, str(path)).lower())
        self.assertIn("rewritten commits", self.line_for(result.stdout, str(path)))

    def test_indentation_only_difference_keeps_the_branch(self):
        # `git cherry` ignores whitespace; the strict patch id does not.
        path = self.worktree("t1", "feat/ticket-1.1-indent")
        (path / "app.py").write_text("def one():\n    return 1\n")
        self.git("add", "app.py", cwd=path)
        self.git("commit", "-m", "add app.py", cwd=path)
        (self.repo / "app.py").write_text("def one():\n  return 1\n")
        self.git("add", "app.py")
        self.git("commit", "-m", "add app.py, reworded")

        result = self.clean("--apply")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(path.exists())
        self.assertIn("feat/ticket-1.1-indent", self.branches())
        self.assertIn("not merged", self.line_for(result.stdout, str(path)))

    def test_content_only_in_a_merge_commit_keeps_the_branch(self):
        # Every non-merge commit is replayed, but the merge commit adds a file of its own.
        path = self.worktree("t1", "feat/ticket-1.1-merge")
        own = self.commit(path, "own.txt")
        self.git("switch", "-c", "side", SPRINT)
        side = self.commit(self.repo, "side.txt")
        self.git("switch", SPRINT)
        for sha in (own, side):
            self.git("cherry-pick", sha)
            self.git("commit", "--amend", "-m", f"reworded {sha[:7]}")
        self.git("branch", "-D", "side")
        self.git("merge", "--no-ff", "--no-commit", side, cwd=path)
        (path / "resolution.txt").write_text("only in the merge\n")
        self.git("add", "resolution.txt", cwd=path)
        self.git("commit", "-m", "merge side", cwd=path)

        result = self.clean("--apply")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(path.exists())
        self.assertIn("feat/ticket-1.1-merge", self.branches())
        self.assertIn("merge commit", self.line_for(result.stdout, str(path)))

    def write(self, where, name, text, message, mode=None):
        (Path(where) / name).write_text(text)
        if mode is not None:
            os.chmod(Path(where) / name, mode)
        self.git("add", name, cwd=where)
        self.git("commit", "-m", message, cwd=where)
        return self.git("rev-parse", "HEAD", cwd=where)

    def replay(self, sha):
        self.git("cherry-pick", sha)
        self.git("commit", "--amend", "-m", f"reworded {sha[:7]}")

    def assert_kept(self, result, path, branch):
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(path.exists())
        self.assertIn(branch, self.branches())
        self.assertIn("not merged", self.line_for(result.stdout, str(path)))

    def assert_removed(self, result, path, branch):
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(path.exists())
        self.assertNotIn(branch, self.branches())
        self.assertIn(f"merged as rewritten commits into {SPRINT}",
                      self.line_for(result.stdout, f"branch {branch}"))

    def test_non_utf8_file_name_is_handled_like_any_other_path(self):
        name = os.fsdecode(b"caf\xe9.txt")
        try:
            (self.repo / name).write_text("base\n")
        except OSError as error:
            # macOS file systems reject names that are not valid UTF-8 (EILSEQ), so the
            # case cannot be set up there; any other error still fails the test.
            if error.errno != errno.EILSEQ:
                raise
            self.skipTest(f"the file system cannot create {name!r}: {error}")
        self.git("add", name)
        self.git("commit", "-m", "add the non-UTF-8 file")
        replayed, other = "feat/ticket-1.1-replayed", "feat/ticket-1.2-other"
        replayed_path = self.worktree("t1", replayed)
        other_path = self.worktree("t2", other)
        for path, text in ((replayed_path, "replayed\n"), (other_path, "other\n")):
            (path / name).write_text(text)
            self.git("add", name, cwd=path)
            self.git("commit", "-m", f"edit {text.strip()}", cwd=path)
        self.replay(self.git("rev-parse", "HEAD", cwd=replayed_path))

        # A real interpreter, whose piped output encodes strictly unless the cleaner says not.
        dry = self.clean(in_process=False)
        self.assertEqual(dry.returncode, 0, dry.stdout + dry.stderr)
        self.assertIn(replayed, self.branches())
        applied = self.clean("--apply", in_process=False)
        self.assert_removed(applied, replayed_path, replayed)
        self.assert_kept(applied, other_path, other)

    def test_same_edit_to_another_copy_of_a_repeated_block_keeps_the_branch(self):
        # Patch ids ignore line numbers: the edit to the second copy has the first's id.
        block = "ctx1\nctx2\nctx3\nvalue = 1\nctx4\nctx5\nctx6\n"
        edited = block.replace("= 1", "= 2")
        self.write(self.repo, "d.txt", block + "sep\n" * 10 + block, "add d.txt")
        branch = "feat/ticket-1.1-dup"
        path = self.worktree("t1", branch)
        self.write(path, "d.txt", edited + "sep\n" * 10 + block, "fix the first block")
        self.write(self.repo, "d.txt", block + "sep\n" * 10 + edited, "fix the second block")

        self.assert_kept(self.clean("--apply"), path, branch)

    def test_deleted_path_still_in_the_base_keeps_the_branch(self):
        self.commit(self.repo, "old.txt")
        branch = "feat/ticket-1.1-delete"
        path = self.worktree("t1", branch)
        self.git("rm", "-q", "old.txt", cwd=path)
        self.git("commit", "-m", "remove old.txt", cwd=path)
        self.commit(self.repo, "other.txt")

        self.assert_kept(self.clean("--apply"), path, branch)

    def test_deleted_path_the_base_also_deleted_is_removed(self):
        self.commit(self.repo, "old.txt")
        branch = "feat/ticket-1.1-delete"
        path = self.worktree("t1", branch)
        self.git("rm", "-q", "old.txt", cwd=path)
        self.git("commit", "-m", "remove old.txt", cwd=path)
        self.replay(self.git("rev-parse", "HEAD", cwd=path))

        self.assert_removed(self.clean("--apply"), path, branch)

    def test_mode_change_missing_from_the_base_keeps_the_branch(self):
        self.write(self.repo, "run.sh", "echo 1\n", "add run.sh", mode=0o644)
        branch = "feat/ticket-1.1-mode"
        path = self.worktree("t1", branch)
        self.write(path, "run.sh", "echo 2\n", "make run.sh executable", mode=0o755)
        self.write(self.repo, "run.sh", "echo 2\n", "change run.sh only", mode=0o644)

        self.assert_kept(self.clean("--apply"), path, branch)

    def test_replay_edited_later_by_the_base_is_removed(self):
        # Sprint 7: the base replays the ticket reworded, then a later ticket edits the file.
        branch = "feat/ticket-1.1-replay"
        path = self.worktree("t1", branch)
        first = self.write(path, "a.txt", "a\n", "add a")
        second = self.write(path, "a.txt", "a\nb\n", "add b")
        self.commit(self.repo, "other.txt")
        for sha in (first, second):
            self.replay(sha)
        self.write(self.repo, "a.txt", "a\nb\nc\n", "a later ticket edits a.txt")

        self.assert_removed(self.clean("--apply"), path, branch)

    def test_base_range_past_the_cap_keeps_the_branch(self):
        branch = "feat/ticket-1.1-capped"
        path = self.rewritten("t1", branch)
        driver = textwrap.dedent(f'''\
            import sys
            sys.path.insert(0, {str(CLEANER.parent)!r})
            import agents_clean
            agents_clean.MAX_BASE_COMMITS = 1
            sys.exit(agents_clean.main(["--apply"]))
        ''')

        result = subprocess.run([sys.executable, "-c", driver], cwd=self.repo, env=self.env,
                                capture_output=True, text=True, check=False)

        self.assert_kept(result, path, branch)
        self.assertIn("more than 1 commits", self.line_for(result.stdout, str(path)))

    def test_rewritten_branch_that_moves_before_the_delete_is_kept(self):
        branch = "feat/ticket-1.1-moved"
        path = self.rewritten("t1", branch)
        self.git("worktree", "remove", str(path))
        tip = self.git("rev-parse", branch)
        moved = self.git("commit-tree", f"{tip}^{{tree}}", "-p", tip, "-m", "late work")
        # Run the cleaner in-process, moving the branch between the scan and the delete.
        driver = textwrap.dedent(f'''\
            import subprocess, sys
            sys.path.insert(0, {str(CLEANER.parent)!r})
            import agents_clean
            scan = agents_clean.plan
            def plan(current):
                actions = scan(current)
                subprocess.run(["git", "update-ref", "refs/heads/{branch}", "{moved}"],
                               check=True)
                return actions
            agents_clean.plan = plan
            sys.exit(agents_clean.main(["--apply"]))
        ''')

        result = subprocess.run([sys.executable, "-c", driver], cwd=self.repo, env=self.env,
                                capture_output=True, text=True, check=False)

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(self.git("rev-parse", branch), moved)
        self.assertIn("failed", self.line_for(result.stdout, f"branch {branch}").lower())

    # --- merged pull requests whose branch is gone ---------------------------------------

    def test_merged_pull_request_found_by_gh_counts_as_merged(self):
        self.git("branch", "feat/ticket-1.1-squashed", SPRINT)
        self.git("switch", "feat/ticket-1.1-squashed")
        tip = self.commit(self.repo, "squashed.txt")
        self.git("switch", SPRINT)
        self.gh_merged({"feat/ticket-1.1-squashed": [{"number": 42, "headRefOid": tip}]})

        result = self.clean()

        line = self.line_for(result.stdout, "branch feat/ticket-1.1-squashed")
        self.assertIn("would delete", line.lower())
        self.assertIn("#42", line)
        calls = [json.loads(c) for c in Path(self.env["FAKE_GH_LOG"]).read_text().splitlines()]
        self.assertIn(["pr", "list", "--head", "feat/ticket-1.1-squashed", "--state", "merged",
                       "--json", "number,headRefOid"], calls)

    def test_commits_after_the_merged_pull_request_are_kept(self):
        self.git("branch", "feat/ticket-1.1-more", SPRINT)
        self.git("switch", "feat/ticket-1.1-more")
        merged_head = self.commit(self.repo, "merged.txt")
        self.commit(self.repo, "later.txt")
        self.git("switch", SPRINT)
        self.gh_merged({"feat/ticket-1.1-more": [{"number": 7, "headRefOid": merged_head}]})

        result = self.clean("--apply")

        self.assertIn("feat/ticket-1.1-more", self.branches())
        self.assertIn("not merged", self.line_for(result.stdout, "feat/ticket-1.1-more"))

    def test_unavailable_gh_keeps_the_branch(self):
        self.git("branch", "feat/ticket-1.1-unknown", SPRINT)
        self.git("switch", "feat/ticket-1.1-unknown")
        self.commit(self.repo, "unknown.txt")
        self.git("switch", SPRINT)
        (self.tmp / "bin" / "gh").write_text("#!/bin/sh\nexit 1\n")

        result = self.clean("--apply")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("feat/ticket-1.1-unknown", self.branches())

    def test_failed_branch_deletion_is_reported_with_exit_code_1(self):
        # gh reports the PR merged, but the tip is not in HEAD: `git branch -d` refuses it.
        self.git("branch", "feat/ticket-1.1-squashed", SPRINT)
        self.git("switch", "feat/ticket-1.1-squashed")
        tip = self.commit(self.repo, "squashed.txt")
        self.git("switch", SPRINT)
        self.gh_merged({"feat/ticket-1.1-squashed": [{"number": 42, "headRefOid": tip}]})

        result = self.clean("--apply")

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("feat/ticket-1.1-squashed", self.branches())
        self.assertIn("failed", self.line_for(result.stdout + result.stderr,
                                              "feat/ticket-1.1-squashed").lower())

    # --- stale locks (#444, template ADR 0040) ---------------------------------------------

    # The Sessions header before and after the Model column (agent-task-state, #718).
    OLD_SESSIONS_HEADER = "| Agent id | Role | Ticket / PR | Worktree | Started | State |"
    SESSIONS_HEADER = "| Agent id | Role | Model | Ticket / PR | Worktree | Started | State |"

    def sessions(self, *rows, name="sprint-1.md", header=OLD_SESSIONS_HEADER):
        """The Lead's Sessions table in docs/tasks/<name> of the main checkout."""
        tasks = self.repo / "docs" / "tasks"
        tasks.mkdir(parents=True, exist_ok=True)
        model = "Model" in header
        lines = ["# Sprint 1", "", "## Sessions", "", header,
                 "|---" * (header.count("|") - 1) + "|"]
        lines += [f"| `{agent}` | implementer |"
                  + (" balanced (small ticket; one tier down) |" if model else "")
                  + f" #1 | `{worktree}` | 10:00 | {state} |"
                  for agent, worktree, state in rows]
        (tasks / name).write_text("\n".join(lines + ["", "## Next", "", "- x", ""]))

    def locked(self, name, branch, merged):
        path, _ = self.ticket(name, branch, merged=merged)
        self.age(path, 2 * 3600)
        self.git("worktree", "lock", str(path))
        return path

    def assert_still_locked(self, path):
        listing = self.git("worktree", "list", "--porcelain").split("\n\n")
        entry = next(e for e in listing if e.startswith(f"worktree {path}\n"))
        self.assertIn("\nlocked", entry)

    def test_a_locked_worktree_of_merged_work_is_reported_stale_and_kept(self):
        path = self.locked("agent-m1", "feat/ticket-1.1-merged", merged=True)

        for args in ([], ["--apply"]):
            with self.subTest(args=args):
                result = self.clean(*args)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                line = self.line_for(result.stdout, f"worktree {path}")
                self.assertTrue(line.startswith("Keep"), line)
                self.assertIn("stale lock", line)
                self.assertIn(f"merged into {SPRINT}", line)
                self.assertIn(f"git worktree unlock {path}", line)
                self.assertTrue(path.exists())
                self.assert_still_locked(path)

    HANDED_BACK_STATES = ("handed back", "stopped", "Handed back")

    @staticmethod
    def handed_back_names(index, state):
        return f"agent-h{index}", f"feat/ticket-1.{index + 1}-open-h{index}"

    def test_the_handed_back_names_differ_on_a_case_insensitive_file_system(self):
        names = [name for index, state in enumerate(self.HANDED_BACK_STATES)
                 for name in self.handed_back_names(index, state)]
        self.assertEqual(len({name.lower() for name in names}), len(names), names)

    def test_a_locked_worktree_of_a_handed_back_agent_is_reported_stale(self):
        for index, state in enumerate(self.HANDED_BACK_STATES):
            with self.subTest(state=state):
                name, branch = self.handed_back_names(index, state)
                path = self.locked(name, branch, merged=False)
                agent = path.name.removeprefix("agent-")
                self.sessions(("other", ".claude/worktrees/agent-other", "running"),
                              (agent, f".claude/worktrees/{path.name}", state))

                result = self.clean("--apply")

                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                line = self.line_for(result.stdout, f"worktree {path}")
                self.assertTrue(line.startswith("Keep"), line)
                self.assertIn("stale lock", line)
                self.assertIn(f"recorded as {state.lower()}", line)
                self.assertIn("sprint-1.md", line)
                self.assert_still_locked(path)

    def test_the_registry_row_is_found_by_agent_id_or_by_worktree(self):
        by_id = self.locked("agent-byid", "feat/ticket-1.1-id", merged=False)
        by_path = self.locked("agent-bypath", "feat/ticket-1.2-path", merged=False)
        self.sessions(("byid", "", "handed back"),
                      ("unknown", str(by_path), "handed back"))

        result = self.clean()

        for path in (by_id, by_path):
            self.assertIn("stale lock", self.line_for(result.stdout, f"worktree {path}"))

    def test_both_sessions_headers_are_read(self):
        for index, header in enumerate((self.OLD_SESSIONS_HEADER, self.SESSIONS_HEADER)):
            with self.subTest(header=header):
                path = self.locked(f"agent-hdr{index}", f"feat/ticket-2.{index + 1}-hdr",
                                   merged=False)
                agent = path.name.removeprefix("agent-")
                self.sessions(("other", ".claude/worktrees/agent-other", "running"),
                              (agent, f".claude/worktrees/{path.name}", "handed back"),
                              name=f"sprint-hdr{index}.md", header=header)

                result = self.clean()

                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                line = self.line_for(result.stdout, f"worktree {path}")
                self.assertIn("stale lock", line)
                self.assertIn("recorded as handed back", line)
                self.assertIn(f"sprint-hdr{index}.md", line)

    def test_a_locked_worktree_of_a_running_agent_is_not_stale(self):
        unmerged = self.locked("agent-run1", "feat/ticket-1.1-open", merged=False)
        self.sessions(("run1", ".claude/worktrees/agent-run1", "running"))
        # A new agent with no commits yet: its branch has nothing past the sprint tip.
        fresh = self.worktree("agent-run2", "worktree-agent-run2")
        self.age(fresh, 2 * 3600)
        self.git("worktree", "lock", str(fresh))

        result = self.clean()

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        for path in (unmerged, fresh):
            line = self.line_for(result.stdout, f"worktree {path}")
            self.assertTrue(line.startswith("Keep"), line)
            self.assertIn("locked", line)
            self.assertNotIn("stale", line)

    # --- gitignored output (#581) --------------------------------------------------------

    def ignore(self, *patterns):
        """Ignore `patterns` in every worktree: info/exclude lives in the common git dir."""
        (self.repo / ".git" / "info").mkdir(exist_ok=True)
        (self.repo / ".git" / "info" / "exclude").write_text("\n".join(patterns) + "\n")

    def put(self, root, name, text):
        path = Path(root) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def test_a_merged_worktree_with_ignored_output_is_kept_and_names_it(self):
        self.ignore("docs/research/", "*.log")
        merged, _ = self.ticket("agent-res", "worktree-agent-res", merged=True)
        self.put(merged, "docs/research/report.md", "findings\n")
        self.put(merged, "build/run.log", "log\n")

        result = self.clean("--apply")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue((merged / "docs" / "research" / "report.md").exists())
        line = self.line_for(result.stdout, f"worktree {merged}")
        self.assertTrue(line.startswith("Keep"), line)
        self.assertIn("gitignored", line)
        self.assertIn("docs/research/report.md", line)
        self.assertIn("build/run.log", line)
        self.assertIn("worktree-agent-res", self.branches())

    def test_ignored_output_that_differs_from_the_main_checkout_keeps_the_worktree(self):
        self.ignore("docs/tasks/")
        merged, _ = self.ticket("t1", "feat/ticket-1.1-merged", merged=True)
        self.put(self.repo, "docs/tasks/plan.md", "old\n")
        self.put(merged, "docs/tasks/plan.md", "new\n")

        result = self.clean()

        line = self.line_for(result.stdout, f"worktree {merged}")
        self.assertTrue(line.startswith("Keep"), line)
        self.assertIn("docs/tasks/plan.md", line)

    def test_ignored_files_the_main_checkout_holds_or_cache_noise_do_not_keep_it(self):
        self.ignore("docs/tasks/", "__pycache__/", "*.pyc", ".pytest_cache/")
        merged, _ = self.ticket("t1", "feat/ticket-1.1-merged", merged=True)
        self.put(self.repo, "docs/tasks/plan.md", "same\n")
        self.put(merged, "docs/tasks/plan.md", "same\n")
        self.put(merged, "pkg/__pycache__/mod.cpython-312.pyc", "x")
        self.put(merged, "loose.pyc", "x")
        self.put(merged, ".pytest_cache/v/cache/nodeids", "[]")

        result = self.clean("--apply")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(merged.exists())
        self.assertIn("Removed", self.line_for(result.stdout, f"worktree {merged}"))

    def test_a_long_list_of_ignored_output_is_cut_short(self):
        self.ignore("out/")
        merged, _ = self.ticket("t1", "feat/ticket-1.1-merged", merged=True)
        for number in range(15):
            self.put(merged, f"out/file{number:02}.txt", "x")

        result = self.clean()

        line = self.line_for(result.stdout, f"worktree {merged}")
        self.assertIn("out/file00.txt", line)
        self.assertNotIn("out/file14.txt", line)
        self.assertIn("and 5 more", line)

    def test_check_fails_when_a_merged_worktree_is_kept_only_for_ignored_output(self):
        self.ignore("docs/drafts/prs/")
        merged, _ = self.ticket("agent-pr", "worktree-agent-pr", merged=True)
        self.put(merged, "docs/drafts/prs/pr_ticket.md", "body\n")

        result = self.clean("--check", in_process=False)

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        line = self.line_for(result.stdout, f"worktree {merged}")
        self.assertTrue(line.startswith("Leftover"), line)
        self.assertIn("docs/drafts/prs/pr_ticket.md", line)
        self.assertIn(self.APPLY, line)

    # --- local sprint branches merged into dev (#825) ------------------------------------

    def test_apply_deletes_a_merged_local_sprint_branch_missing_on_origin(self):
        closed = "feat/sprint-0-closed"
        self.git("switch", "-c", closed)
        self.commit(self.repo, "sprint-end.txt")
        self.git("switch", "dev")
        self.git("merge", "--no-ff", "-m", f"merge {closed}", closed)

        result = self.clean("--apply")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn(closed, self.branches())
        self.assertIn(SPRINT, self.branches())
        self.assertIn("Deleted", self.line_for(result.stdout, closed))

    def test_the_current_sprint_branch_is_not_deleted(self):
        local = "feat/sprint-9-local"
        self.git("switch", "-c", local)
        self.commit(self.repo, "only-local.txt")
        self.git("switch", "dev")
        self.git("merge", "--no-ff", "-m", f"merge {local}", local)
        self.git("switch", local)

        result = self.clean("--apply")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(local, self.branches())
        self.assertIn("current checkout", self.line_for(result.stdout, local).lower())

    # --- the gate: --check, and what --apply adds (#744, #750) ----------------------------

    APPLY = "python3 scripts/agents_clean.py --apply"

    def leftovers(self):
        """A merged runtime branch whose worktree was removed by hand, a prunable entry (its
        directory deleted), and an agent directory git does not list."""
        old, _ = self.ticket("agent-old", "worktree-agent-old", merged=True)
        self.git("worktree", "remove", str(old))
        gone = self.worktree("agent-gone", "worktree-agent-gone")
        shutil.rmtree(gone)
        stray = self.repo / ".claude" / "worktrees" / "agent-stray"
        stray.mkdir(parents=True)
        (stray / "notes.txt").write_text("left behind\n")
        return gone, stray

    def snapshot(self):
        """Refs, the worktree listing, and the agent directory's entries."""
        agents = self.repo / ".claude" / "worktrees"
        return (self.git("for-each-ref", "--format=%(refname) %(objectname)"),
                self.git("worktree", "list", "--porcelain"),
                sorted(os.listdir(agents)) if agents.is_dir() else [])

    def test_check_exits_1_and_names_each_leftover_with_the_command_that_clears_it(self):
        gone, stray = self.leftovers()

        result = self.clean("--check", in_process=False)  # a real interpreter, end to end

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        branch = self.line_for(result.stdout, "branch worktree-agent-old")
        self.assertTrue(branch.startswith("Leftover"), branch)
        self.assertIn(self.APPLY, branch)
        prunable = self.line_for(result.stdout, f"worktree {gone}")
        self.assertTrue(prunable.startswith("Leftover"), prunable)
        self.assertIn(self.APPLY, prunable)
        directory = self.line_for(result.stdout, str(stray))
        self.assertTrue(directory.startswith("Leftover"), directory)
        self.assertIn("not a registered worktree", directory)
        self.assertIn("3 leftover", result.stdout)

    def test_check_writes_nothing(self):
        self.leftovers()
        self.locked("agent-lk", "feat/ticket-1.1-locked", merged=True)
        self.ticket("t2", "feat/ticket-1.2-merged", merged=True)
        before = self.snapshot()

        result = self.clean("--check")

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(self.snapshot(), before)

    def test_check_passes_on_a_clean_repository(self):
        result = self.clean("--check")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("Leftover", result.stdout)

    def test_check_passes_while_only_a_running_agent_worktree_exists(self):
        fresh = self.worktree("agent-live", "worktree-agent-live")
        self.git("worktree", "lock", str(fresh))
        working = self.running_agent("agent-work", "feat/ticket-1.3-work")
        self.git("worktree", "lock", str(working))

        result = self.clean("--check")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("Leftover", result.stdout)

    def test_check_names_a_stale_lock_with_the_lead_unlock_and_its_evidence(self):
        # The Lead unlocks, after checking that the agent has stopped (#937 item 2, #945).
        path = self.locked("agent-st", "feat/ticket-1.1-stale", merged=True)

        result = self.clean("--check")

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        line = self.line_for(result.stdout, f"worktree {path}")
        self.assertTrue(line.startswith("Leftover"), line)
        self.assertIn("stale lock", line)
        self.assertIn(f"the Lead runs `git worktree unlock {path}`", line)
        self.assertIn("a final SubagentStop record for agent id `st`", line)
        self.assertIn(".agents/state/agent_records.jsonl", line)
        self.assertIn("`stopped` in the Sessions table after a `TaskStop`", line)
        self.assertIn("nothing in the template unlocks it", line)
        self.assertNotIn("maintainer", line)
        self.assert_still_locked(path)

    def test_a_stale_lock_line_states_the_unlock_instruction_once(self):
        # #1019: the kept reason and the leftover each held an unlock sentence.
        path = self.locked("agent-once", "feat/ticket-1.1-once", merged=True)

        for args in (["--check"], []):
            with self.subTest(args=args):
                line = self.line_for(self.clean(*args).stdout, f"worktree {path}")
                self.assertEqual(line.count("git worktree unlock"), 1, line)
                self.assertEqual(line.count("the Lead runs"), 1, line)
                self.assertNotIn("once its agent has stopped", line)
                self.assertIn("a final SubagentStop record", line)

    def test_an_old_lock_line_states_the_unlock_instruction_once(self):
        path, _ = self.ticket("agent-old3", "feat/ticket-1.1-old3", merged=False)
        self.git("worktree", "lock", str(path))
        self.cut_next_sprint(delay=3 * 86400)

        for args in (["--check"], []):
            with self.subTest(args=args):
                line = self.line_for(self.clean(*args).stdout, f"worktree {path}")
                self.assertEqual(line.count("git worktree unlock"), 1, line)
                self.assertEqual(line.count("the Lead runs"), 1, line)
                self.assertNotIn("once its agent has stopped", line)

    def test_check_names_a_removable_worktree(self):
        merged, _ = self.ticket("t1", "feat/ticket-1.1-merged", merged=True)

        result = self.clean("--check")

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(self.APPLY, self.line_for(result.stdout, f"worktree {merged}"))
        self.assertTrue(merged.exists())

    def test_a_branch_gh_cannot_judge_fails_the_check_and_apply_keeps_it(self):
        self.git("branch", "feat/ticket-1.1-unknown", SPRINT)
        self.git("switch", "feat/ticket-1.1-unknown")
        self.commit(self.repo, "unknown.txt")
        self.git("switch", SPRINT)
        (self.tmp / "bin" / "gh").write_text("#!/bin/sh\necho 'HTTP 502' >&2\nexit 1\n")

        result = self.clean("--check")

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        line = self.line_for(result.stdout, "branch feat/ticket-1.1-unknown")
        self.assertTrue(line.startswith("Leftover"), line)
        self.assertIn("unjudged (gh failed)", line)

        applied = self.clean("--apply")

        self.assertIn("feat/ticket-1.1-unknown", self.branches())
        self.assertIn("unjudged (gh failed)",
                      self.line_for(applied.stdout, "branch feat/ticket-1.1-unknown"))

    def test_apply_prunes_a_missing_entry_keeps_a_locked_one_and_names_a_directory(self):
        gone, stray = self.leftovers()
        held = self.worktree("agent-held", "worktree-agent-held")
        self.git("worktree", "lock", str(held))
        shutil.rmtree(held)

        result = self.clean("--apply")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn(gone, self.worktrees())
        self.assertIn("Pruned", self.line_for(result.stdout, f"worktree {gone}"))
        self.assertIn(held, self.worktrees())
        self.assertNotIn("worktree-agent-old", self.branches())
        self.assertNotIn("worktree-agent-gone", self.branches())
        self.assertIn("worktree-agent-held", self.branches())
        self.assertTrue((stray / "notes.txt").exists())
        line = self.line_for(result.stdout, str(stray))
        self.assertTrue(line.startswith("Keep"), line)
        self.assertIn("not a registered worktree", line)

    def test_check_and_apply_are_exclusive(self):
        result = self.clean("--check", "--apply")

        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)

    # --- ephemeral documentation hygiene -------------------------------------------------

    def test_check_fails_on_unarchived_pr_drafts_and_stale_verdicts(self):
        draft = self.repo / "docs" / "drafts" / "prs" / "pr_ticket.md"
        draft.parent.mkdir(parents=True, exist_ok=True)
        draft.write_text("body\n")
        verdict = self.repo / "docs" / "tasks" / "ticket-1.1-verdict.txt"
        verdict.parent.mkdir(parents=True, exist_ok=True)
        verdict.write_text("APPROVE\n")

        result = self.clean("--check", in_process=False)

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        line_draft = self.line_for(result.stdout, "docs/drafts/prs/pr_ticket.md")
        self.assertTrue(line_draft.startswith("Leftover:"), line_draft)
        self.assertIn(self.APPLY, line_draft)
        line_verdict = self.line_for(result.stdout, "docs/tasks/ticket-1.1-verdict.txt")
        self.assertTrue(line_verdict.startswith("Leftover:"), line_verdict)
        self.assertIn(self.APPLY, line_verdict)

    def test_apply_removes_unarchived_pr_drafts_and_stale_verdicts(self):
        draft = self.repo / "docs" / "drafts" / "prs" / "pr_ticket.md"
        draft.parent.mkdir(parents=True, exist_ok=True)
        draft.write_text("body\n")
        verdict = self.repo / "docs" / "tasks" / "ticket-1.1-verdict.txt"
        verdict.parent.mkdir(parents=True, exist_ok=True)
        verdict.write_text("APPROVE\n")

        result = self.clean("--apply")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(draft.exists())
        self.assertFalse(verdict.exists())
        self.assertIn("docs/drafts/prs/pr_ticket.md", result.stdout)
        self.assertIn("docs/tasks/ticket-1.1-verdict.txt", result.stdout)

    def test_check_passes_when_ephemeral_documentation_is_clean(self):
        result = self.clean("--check", in_process=False)

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("Leftover", result.stdout)

    # --- --remote: the merged ticket heads on origin (#786) ---------------------------------

    def remote_head(self, branch, merged=None, open_pr=False, moved=False, base=None):
        """Push `branch` with one commit from the sprint branch; `merged` gives it a merged PR at
        its tip (or, with `moved`, at its first commit, before one more is pushed). `base` gives
        each PR that base and the merged one a merge commit (#1092)."""
        self.git("switch", "-c", branch, SPRINT)
        tip = self.commit(self.repo, branch.replace("/", "-") + ".txt")
        if moved:
            self.commit(self.repo, branch.replace("/", "-") + "-later.txt")
        self.git("push", "origin", branch)
        self.git("switch", SPRINT)
        self.git("branch", "-D", branch)
        pulls = []
        if merged:
            pulls.append({"number": merged, "state": "MERGED", "headRefOid": tip})
        if open_pr:
            pulls.append({"number": 99, "state": "OPEN", "headRefOid": tip})
        if base:
            for pull in pulls:
                pull["baseRefName"] = base
                if pull["state"] == "MERGED":
                    pull["mergeCommit"] = {"oid": f"{pull['number']:0<40}"}
        return pulls

    def delete_lines(self, output):
        return [line.strip() for line in output.splitlines() if " origin --delete " in line]

    @staticmethod
    def leased(heads, *names):
        """The leased delete `--remote` prints for each head of `names`, at its merged tip."""
        return [f"git push --force-with-lease=refs/heads/{name}:{heads[name][0]['headRefOid']} "
                f"origin --delete {name}" for name in names]

    def test_remote_lists_merged_ticket_heads_with_one_leased_delete_each(self):
        heads = {"feat/ticket-1.1-alpha": self.remote_head("feat/ticket-1.1-alpha", merged=41),
                 "fix/ticket-1.2-beta": self.remote_head("fix/ticket-1.2-beta", merged=42),
                 "feat/ticket-1.3-open": self.remote_head("feat/ticket-1.3-open"),
                 "feat/ticket-1.4-moved": self.remote_head("feat/ticket-1.4-moved", merged=44,
                                                           moved=True),
                 "feat/ticket-1.5-reused": self.remote_head("feat/ticket-1.5-reused", merged=45,
                                                            open_pr=True),
                 "feat/some-feature": self.remote_head("feat/some-feature", merged=46)}
        self.gh_merged(heads)
        remote_before, local_before = self.remote_branches(), self.branches()

        result = self.clean("--remote")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        # AC5: one delete per head, each leased on the tip that was judged (#1317).
        self.assertEqual(self.delete_lines(result.stdout),
                         self.leased(heads, "feat/ticket-1.1-alpha", "fix/ticket-1.2-beta"))
        self.assertIn("#41", self.line_for(result.stdout, "feat/ticket-1.1-alpha at"))
        self.assertIn("no merged PR", self.line_for(result.stdout, "feat/ticket-1.3-open"))
        self.assertIn("not the head of merged PR",
                      self.line_for(result.stdout, "feat/ticket-1.4-moved"))
        self.assertIn("#99", self.line_for(result.stdout, "feat/ticket-1.5-reused"))
        self.assertNotIn("feat/some-feature", result.stdout)
        self.assertNotIn(SPRINT + " ", result.stdout)
        self.assertIn("AGENTS.md Section 5", result.stdout)
        # It deletes nothing, on origin or here, and reads origin without fetching.
        self.assertEqual(self.remote_branches(), remote_before)
        self.assertEqual(self.branches(), local_before)
        calls = [json.loads(c) for c in Path(self.env["FAKE_GH_LOG"]).read_text().splitlines()]
        self.assertTrue(calls)
        self.assertTrue(all(c[:2] == ["pr", "list"] for c in calls), calls)

    def test_remote_without_merged_ticket_heads_prints_no_command(self):
        self.gh_merged({"feat/ticket-1.1-open": self.remote_head("feat/ticket-1.1-open")})

        result = self.clean("--remote")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.delete_lines(result.stdout), [])
        self.assertIn("No merged ticket head", result.stdout)

    def test_remote_heads_gh_cannot_judge_are_named_and_exit_1(self):
        self.gh_merged({"feat/ticket-1.1-alpha": self.remote_head("feat/ticket-1.1-alpha",
                                                                  merged=41)})
        (self.tmp / "bin" / "gh").write_text("#!/bin/sh\nexit 1\n")

        result = self.clean("--remote")

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(self.delete_lines(result.stdout), [])
        self.assertIn("unjudged", self.line_for(result.stdout, "feat/ticket-1.1-alpha"))

    # --- --remote --sprint: one sprint's merged ticket heads (#1092) --------------------------

    def sprint_issue(self, body):
        Path(self.env["FAKE_GH_ISSUES"]).write_text(json.dumps({"7": body}))

    def test_remote_sprint_lists_only_that_sprints_merged_ticket_heads(self):
        self.sprint_issue(f"**Sprint branch**: `{SPRINT}`\n**Goal**: demo\n")
        other = "feat/sprint-2-next"
        heads = {
            "feat/ticket-1.1-alpha": self.remote_head("feat/ticket-1.1-alpha", merged=41,
                                                      base=SPRINT),
            "fix/ticket-1.2-beta": self.remote_head("fix/ticket-1.2-beta", merged=42, base=SPRINT),
            "feat/ticket-1.3-open": self.remote_head("feat/ticket-1.3-open", merged=43,
                                                     open_pr=True, base=SPRINT),
            "feat/ticket-1.4-moved": self.remote_head("feat/ticket-1.4-moved", merged=44,
                                                      moved=True, base=SPRINT),
            "feat/ticket-2.1-other": self.remote_head("feat/ticket-2.1-other", merged=51,
                                                      base=other),
        }
        # The sprint's merged changelog head is listed with the ticket heads (AC7, #1194).
        heads["docs/sprint-1-changelog"] = self.remote_head("docs/sprint-1-changelog", merged=61,
                                                            base=SPRINT)
        # Branches that are never ticket heads, each with a PR merged into the sprint branch.
        for name in ("hotfix/1.2.4-fix", "chore/release-v1.3.0", "proto/demo",
                     "feat/sprint-3-later", "feat/some-feature"):
            heads[name] = self.remote_head(name, merged=60, base=SPRINT)
        for name in ("main", "dev", SPRINT):
            heads[name] = [{"number": 70, "state": "MERGED", "baseRefName": SPRINT,
                            "headRefOid": self.git("rev-parse", f"origin/{name}"),
                            "mergeCommit": {"oid": "7" * 40}}]
        self.gh_merged(heads)
        remote_before, local_before = self.remote_branches(), self.branches()

        result = self.clean("--remote", "--sprint", "7")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.delete_lines(result.stdout),
                         self.leased(heads, "docs/sprint-1-changelog", "feat/ticket-1.1-alpha",
                                     "fix/ticket-1.2-beta"))
        alpha = self.line_for(result.stdout, "feat/ticket-1.1-alpha at")
        self.assertIn("#41", alpha)
        self.assertIn("merge 410000000000", alpha)
        self.assertIn("merge 420000000000", self.line_for(result.stdout, "fix/ticket-1.2-beta at"))
        changelog = self.line_for(result.stdout, "docs/sprint-1-changelog at")
        self.assertIn("#61", changelog)
        self.assertIn("merge 610000000000", changelog)
        self.assertIn("#99", self.line_for(result.stdout, "feat/ticket-1.3-open"))
        self.assertIn("not the head", self.line_for(result.stdout, "feat/ticket-1.4-moved"))
        self.assertIn(SPRINT, result.stdout)
        for name in ("feat/ticket-2.1-other", "hotfix/", "chore/release", "proto/demo",
                     "feat/sprint-3-later", "feat/some-feature"):
            with self.subTest(name=name):
                self.assertNotIn(name, result.stdout)
        for name in ("main", "dev", SPRINT):
            with self.subTest(name=name):
                self.assertNotIn(f"Kept: {name} ", result.stdout)
                self.assertNotIn(f"head: {name} ", result.stdout)
        self.assertIn("AGENTS.md Section 5", result.stdout)
        self.assertEqual(self.remote_branches(), remote_before)
        self.assertEqual(self.branches(), local_before)
        calls = [json.loads(c) for c in Path(self.env["FAKE_GH_LOG"]).read_text().splitlines()]
        self.assertIn(["issue", "view", "7", "--json", "body"], calls)

    def test_remote_sprint_delete_step_points_to_section_9_for_who_runs_it(self):
        # #1478 AC3: the delete step names the sprint's delete command and the leased command
        # of each head, and points to agent-delivery Section 9 for who runs them, so a cleanup
        # that CI runs (#1494) does not make it wrong: it names no role.
        self.sprint_issue(f"**Sprint branch**: `{SPRINT}`\n")
        heads = {"feat/ticket-1.1-alpha": self.remote_head("feat/ticket-1.1-alpha", merged=41,
                                                           base=SPRINT)}
        self.gh_merged(heads)

        result = self.clean("--remote", "--sprint", "7")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        step = self.line_for(result.stdout, "--remote --delete --sprint 7")
        self.assertIn("`python3 scripts/agents_clean.py --remote --delete --sprint 7`", step)
        self.assertIn("one per head, each leased on the tip listed above", step)
        self.assertIn("`agent-delivery` Section 9, Remote ticket heads", step)
        self.assertNotIn("maintainer", step)
        self.assertNotIn("Lead", step)
        self.assertEqual(self.delete_lines(result.stdout),
                         self.leased(heads, "feat/ticket-1.1-alpha"))

    # --- remote_cleanup: ci, the sprint cleanup workflow (#1494 AC8) -------------------------

    CI_SWEEP = "`gh workflow run sprint-cleanup.yml -f delete=true`"

    def test_remote_under_ci_names_the_workflow_and_the_hand_commands_as_fallbacks(self):
        self.write_config(json.dumps({"remote_cleanup": "ci"}))
        self.sprint_issue(f"**Sprint branch**: `{SPRINT}`\n")
        heads = {"feat/ticket-1.1-alpha": self.remote_head("feat/ticket-1.1-alpha", merged=41,
                                                           base=SPRINT)}
        self.gh_merged(heads)
        remote_before = self.remote_branches()

        result = self.clean("--remote", "--sprint", "7")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        step = self.line_for(result.stdout, "deleted by CI")
        self.assertIn("deleted by CI when the maintainer merges the sprint PR", step)
        self.assertIn("(remote_cleanup is ci: `.github/workflows/sprint-cleanup.yml`", step)
        self.assertIn("recorded on the sprint issue", step)
        self.assertIn("only as fallbacks", step)
        self.assertIn(self.CI_SWEEP, step)
        self.assertIn("`python3 scripts/agents_clean.py --remote --delete --sprint 7`", step)
        self.assertIn("`agent-delivery` Section 9, Remote ticket heads", step)
        self.assertLess(step.index("deleted by CI"), step.index("only as fallbacks"))
        self.assertLess(step.index("only as fallbacks"), step.index("gh workflow run"))
        self.assertLess(step.index("only as fallbacks"), step.index("--remote --delete"))
        self.assertNotIn("Delete them with", result.stdout)
        # The leased commands stay listed, as the last fallback; nothing is deleted.
        self.assertEqual(self.delete_lines(result.stdout),
                         self.leased(heads, "feat/ticket-1.1-alpha"))
        self.assertEqual(self.remote_branches(), remote_before)

    def test_remote_under_per_pr_or_sprint_batch_keeps_its_listing(self):
        self.sprint_issue(f"**Sprint branch**: `{SPRINT}`\n")
        self.gh_merged({"feat/ticket-1.1-alpha": self.remote_head(
            "feat/ticket-1.1-alpha", merged=41, base=SPRINT)})
        unset = self.clean("--remote", "--sprint", "7")
        self.assertIn("Delete them with", unset.stdout)
        for value in ("per_pr", "sprint_batch"):
            with self.subTest(remote_cleanup=value):
                self.write_config(json.dumps({"remote_cleanup": value}))
                result = self.clean("--remote", "--sprint", "7")
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(result.stdout, unset.stdout)

    def test_apply_under_ci_says_ci_deletes_a_sprint_branch_still_on_origin(self):
        self.git("switch", "dev")
        tip = self.git("rev-parse", f"refs/remotes/origin/{SPRINT}")
        unset = self.line_for(self.clean("--apply").stdout, f"sprint branch {SPRINT}")
        self.assertEqual(unset, f"Keep sprint branch {SPRINT}: still on origin")
        for value in ("per_pr", "sprint_batch"):
            with self.subTest(remote_cleanup=value):
                self.write_config(json.dumps({"remote_cleanup": value}))
                self.assertEqual(self.line_for(self.clean("--apply").stdout,
                                               f"sprint branch {SPRINT}"), unset)
        self.write_config(json.dumps({"remote_cleanup": "ci"}))

        result = self.clean("--apply")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        line = self.line_for(result.stdout, f"sprint branch {SPRINT}")
        self.assertTrue(line.startswith(f"Keep sprint branch {SPRINT}: still on origin"), line)
        self.assertIn("deleted by CI when the maintainer merges the sprint PR", line)
        self.assertIn("remote_cleanup is ci", line)
        self.assertIn("only as fallbacks", line)
        self.assertIn(self.CI_SWEEP, line)
        self.assertIn(f"`git push --force-with-lease=refs/heads/{SPRINT}:{tip} origin --delete "
                      f"{SPRINT}`", line)
        self.assertIn("`agent-delivery` Section 9, Remote ticket heads", line)
        self.assertLess(line.index("deleted by CI"), line.index("only as fallbacks"))
        self.assertIn(SPRINT, self.branches())
        self.assertIn(SPRINT, self.remote_branches())

    def test_remote_sprint_without_merged_heads_prints_no_command(self):
        self.sprint_issue(f"**Sprint branch**: `{SPRINT}`\n")
        self.gh_merged({"feat/ticket-2.1-other": self.remote_head(
            "feat/ticket-2.1-other", merged=51, base="feat/sprint-2-next")})

        result = self.clean("--remote", "--sprint", "7")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.delete_lines(result.stdout), [])
        self.assertIn("No merged ticket head", result.stdout)

    def test_remote_sprint_without_a_sprint_branch_line_exits_1(self):
        self.gh_merged({"feat/ticket-1.1-alpha": self.remote_head(
            "feat/ticket-1.1-alpha", merged=41, base=SPRINT)})
        for body in ("A patch sprint: no sprint branch line.\n",
                     "**Sprint branch**: `dev`\n"):
            with self.subTest(body=body):
                self.sprint_issue(body)
                result = self.clean("--remote", "--sprint", "7")
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertEqual(self.delete_lines(result.stdout), [])
                self.assertIn("Sprint branch", result.stderr)

    def test_remote_sprint_with_an_unreadable_issue_exits_1(self):
        self.sprint_issue(f"**Sprint branch**: `{SPRINT}`\n")

        result = self.clean("--remote", "--sprint", "8")

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("#8", result.stderr)

    def test_sprint_needs_remote(self):
        for args in (("--sprint", "7"), ("--sprint", "7", "--apply"), ("--sprint", "7", "--check"),
                     ("--remote", "--sprint", "x")):
            with self.subTest(args=args):
                result = self.clean(*args)
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)

    def test_remote_is_exclusive_with_apply_and_check(self):
        for other in ("--apply", "--check"):
            with self.subTest(other=other):
                result = self.clean("--remote", other)
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)

    def test_remote_sprint_keeps_and_names_an_unmerged_changelog_head(self):
        """AC8 (#1194): the sprint's changelog head is listed only once its PR merged."""
        self.sprint_issue(f"**Sprint branch**: `{SPRINT}`\n")
        name = "docs/sprint-1-changelog"
        open_heads = {name: self.remote_head(name, open_pr=True, base=SPRINT)}
        for case, heads, reason in (("open PR", open_heads, "#99"),
                                    ("no PR", {}, "no merged PR")):
            for delete in ((), ("--delete",)):
                with self.subTest(case=case, delete=delete):
                    self.gh_merged(heads)
                    result = self.clean("--remote", *delete, "--sprint", "7")
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    self.assertEqual(self.delete_lines(result.stdout), [])
                    self.assertIn(reason, self.line_for(result.stdout, f"Kept: {name} at"))
                    self.assertIn(name, self.remote_branches())

    # --- --remote --delete: each merged head deleted on its own, leased (#1317) ---------------

    ALPHA, BETA, GAMMA = "feat/ticket-1.1-alpha", "fix/ticket-1.2-beta", "fix/ticket-1.3-gamma"
    OPEN = "feat/ticket-1.4-open"

    def delete_fixture(self):
        """Three merged ticket heads of the sprint and one an open PR uses, sorted as the
        script judges them: ALPHA, OPEN, BETA, GAMMA."""
        heads = {name: self.remote_head(name, merged=number, base=SPRINT)
                 for name, number in ((self.ALPHA, 41), (self.BETA, 42), (self.GAMMA, 43))}
        heads[self.OPEN] = self.remote_head(self.OPEN, merged=44, open_pr=True, base=SPRINT)
        self.gh_merged(heads)
        self.sprint_issue(f"**Sprint branch**: `{SPRINT}`\n")
        return heads

    def on_judging(self, head, *git_args):
        """Run `git <git_args>` in the clone while gh judges `head`: after the heads before it
        were judged, before any delete runs."""
        Path(self.env["FAKE_GH_HOOKS"]).write_text(json.dumps(
            {head: ["git", "-C", str(self.repo), *git_args]}))

    def test_remote_delete_deletes_each_merged_head_and_names_it(self):
        """AC1: each listed head still at its judged tip is deleted and named."""
        self.delete_fixture()

        result = self.clean("--remote", "--delete", "--sprint", "7")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.remote_branches(), {"main", "dev", SPRINT, self.OPEN})
        for name in (self.ALPHA, self.BETA, self.GAMMA):
            with self.subTest(name=name):
                self.line_for(result.stdout, f"Deleted: {name}")
        self.assertIn("#99", self.line_for(result.stdout, f"Kept: {self.OPEN} at"))
        self.assertIn("3 deleted, 0 already gone, 0 kept",
                      self.line_for(result.stdout, "Summary:"))

    def test_remote_delete_counts_a_head_already_gone_as_done(self):
        """AC2: a listed head gone from origin is already gone; the others are still deleted,
        where the plain batched command deletes none of them."""
        heads = self.delete_fixture()
        self.git("push", "origin", "--delete", self.ALPHA)
        plain = subprocess.run(["git", "push", "origin", "--delete", self.ALPHA, self.BETA,
                                self.GAMMA], cwd=self.repo, env=self.env, capture_output=True,
                               text=True, check=False)
        self.assertNotEqual(plain.returncode, 0, plain.stdout + plain.stderr)
        self.assertLessEqual({self.BETA, self.GAMMA}, self.remote_branches())
        # ALPHA is back for the listing, then gone before the deletes run.
        self.git("push", "origin", f"{heads[self.ALPHA][0]['headRefOid']}:refs/heads/{self.ALPHA}")
        self.on_judging(self.GAMMA, "push", "origin", "--delete", self.ALPHA)

        result = self.clean("--remote", "--delete", "--sprint", "7")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.line_for(result.stdout, f"Merged ticket head: {self.ALPHA} at")
        self.line_for(result.stdout, f"Already gone: {self.ALPHA}")
        self.line_for(result.stdout, f"Deleted: {self.BETA}")
        self.line_for(result.stdout, f"Deleted: {self.GAMMA}")
        self.assertEqual(self.remote_branches(), {"main", "dev", SPRINT, self.OPEN})
        self.assertIn("2 deleted, 1 already gone, 0 kept",
                      self.line_for(result.stdout, "Summary:"))

    def test_remote_delete_keeps_a_head_that_moved_and_deletes_the_others(self):
        """AC3: the lease refuses the delete of a head that moved off its judged tip; it is
        kept with the reason, the others are deleted, and the run exits 1."""
        heads = self.delete_fixture()
        self.git("switch", "-c", "later", heads[self.BETA][0]["headRefOid"])
        later = self.commit(self.repo, "later.txt")
        self.git("switch", SPRINT)
        self.on_judging(self.GAMMA, "push", "origin", f"{later}:refs/heads/{self.BETA}")

        result = self.clean("--remote", "--delete", "--sprint", "7")

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(self.git("rev-parse", f"refs/heads/{self.BETA}", cwd=self.remote), later)
        kept = self.line_for(result.stdout, f"Kept: {self.BETA}:")
        self.assertIn(later[:12], kept)
        self.assertIn("stale info", kept)
        self.line_for(result.stdout, f"Deleted: {self.ALPHA}")
        self.line_for(result.stdout, f"Deleted: {self.GAMMA}")
        self.assertEqual(self.remote_branches(), {"main", "dev", SPRINT, self.OPEN, self.BETA})
        self.assertIn("2 deleted, 0 already gone, 1 kept",
                      self.line_for(result.stdout, "Summary:"))

    def test_remote_delete_deletes_nothing_when_the_listing_fails(self):
        """A listing that cannot be read deletes nothing and exits 1 (review of #1474):
        origin's heads (`git ls-remote`, while a push would still work), the sprint issue, or
        `gh` judging the heads."""
        self.delete_fixture()
        before = self.remote_branches()
        cases = (
            ("ls-remote", ("config", "remote.origin.uploadpack", "false"), ("--sprint", "7"),
             "ls-remote"),
            ("sprint issue", None, ("--sprint", "8"), "#8"),
            ("gh", None, (), None),  # last: gh fails from here on
        )
        for case, config, sprint, named in cases:
            with self.subTest(case=case):
                if config:
                    self.git(*config)
                if case == "gh":
                    (self.tmp / "bin" / "gh").write_text("#!/bin/sh\nexit 1\n")
                result = self.clean("--remote", "--delete", *sprint)
                if config:
                    self.git("config", "--unset", config[1])
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertEqual(self.remote_branches(), before)
                self.assertNotIn("Deleted:", result.stdout)
                if named:
                    self.assertIn(named, result.stderr)
                else:
                    self.assertIn("unjudged", self.line_for(result.stdout, f"Kept: {self.ALPHA}"))

    def test_remote_delete_deletes_nothing_when_gh_cannot_judge_one_head(self):
        """A head `gh` cannot judge leaves the listing incomplete, so the run deletes none of
        the heads it did judge and exits 1 (second review of #1474): run again once `gh`
        works."""
        heads = self.delete_fixture()
        heads[self.BETA] = "gh down"  # `gh pr list` prints no list for BETA alone
        self.gh_merged(heads)
        before = self.remote_branches()

        result = self.clean("--remote", "--delete", "--sprint", "7")

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(self.remote_branches(), before)
        self.assertNotIn("Deleted:", result.stdout)
        self.assertIn("unjudged", self.line_for(result.stdout, f"Kept: {self.BETA}"))
        self.line_for(result.stdout, f"Merged ticket head: {self.ALPHA} at")
        self.assertIn("deleted nothing", self.line_for(result.stdout, "unjudged head").lower())

    def test_delete_needs_remote(self):
        for args in (("--delete",), ("--delete", "--apply"), ("--delete", "--check")):
            with self.subTest(args=args):
                result = self.clean(*args)
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertEqual(self.remote_branches(), {"main", "dev", SPRINT})

    # --- the Sessions table's State or Status column (#747 item 8) ---------------------------

    def test_a_status_column_is_read_as_the_state(self):
        path = self.locked("agent-st1", "feat/ticket-1.1-status", merged=False)
        self.sessions(("st1", f".claude/worktrees/{path.name}", "handed back"),
                      header="| Agent id | Role | Ticket / PR | Worktree | Started | Status |")

        result = self.clean()

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        line = self.line_for(result.stdout, f"worktree {path}")
        self.assertIn("stale lock", line)
        self.assertIn("recorded as handed back", line)
        self.assertNotIn("Warning", result.stdout + result.stderr)

    def test_a_sessions_table_without_state_or_status_warns_once(self):
        path = self.locked("agent-ns1", "feat/ticket-1.1-nostate", merged=False)
        self.sessions(("ns1", f".claude/worktrees/{path.name}", "handed back"),
                      ("ns2", ".claude/worktrees/agent-ns2", "stopped"), name="sprint-ns.md",
                      header="| Agent id | Role | Ticket / PR | Worktree | Started | Phase |")

        result = self.clean()

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        warnings = [line for line in (result.stdout + result.stderr).splitlines()
                    if line.startswith("Warning")]
        self.assertEqual(len(warnings), 1, result.stdout + result.stderr)
        self.assertIn(os.path.join("docs", "tasks", "sprint-ns.md"), warnings[0])
        self.assertIn("State", warnings[0])
        self.assertIn("Status", warnings[0])
        self.assertNotIn("stale", self.line_for(result.stdout, f"worktree {path}"))

    # --- fix-round leftovers: by upstream and by stop record (#747 items 1 and 5) -------------

    TICKET = "feat/ticket-1.1-real"

    def fix_round(self, branch="ticket-1.1-nits", push=True):
        """A ticket branch on the remote, and a fix round's improvised `branch` tracking it,
        with one commit pushed to the ticket branch when `push`; the round's worktree is gone.
        Returns the improvised branch's tip."""
        if self.TICKET not in self.branches():
            path, _ = self.ticket("t-real", self.TICKET, merged=False, push=True)
            self.git("worktree", "remove", str(path))
            self.git("branch", "-q", "-u", f"origin/{self.TICKET}", self.TICKET)
        self.git("fetch", "-q", "origin")
        path = self.repo / ".claude" / "worktrees" / "agent-fix"
        self.git("worktree", "add", "--track", "-b", branch, str(path), f"origin/{self.TICKET}")
        tip = self.commit(path, f"{branch.replace('/', '-')}.txt")
        if push:
            self.git("push", "-q", "origin", f"HEAD:refs/heads/{self.TICKET}", cwd=path)
        self.git("worktree", "remove", str(path))
        return tip

    def stop_record(self, branch, head, worktree=None):
        """A SubagentStop record in the main checkout's agent records (#584)."""
        records = self.repo / ".agents" / "state" / "agent_records.jsonl"
        records.parent.mkdir(parents=True, exist_ok=True)
        record = {"record": "session", "v": 1, "event": "stop", "outcome": "stopped",
                  "agent_type": "implementer", "agent_id": "x1", "branch": branch, "head": head,
                  "worktree": worktree or str(self.repo / ".claude" / "worktrees" / "agent-x1")}
        with records.open("a") as handle:
            handle.write(json.dumps(record) + "\n")

    def clean_without_env_records(self, *args):
        self.env.pop("AGENT_RECORDS_FILE", None)
        return self.clean(*args)

    def test_a_branch_tracking_a_ticket_branch_is_removed_once_in_the_merged_pr_head(self):
        tip = self.fix_round()
        self.gh_merged({self.TICKET: [{"number": 9, "headRefOid": tip, "state": "MERGED"}]})

        result = self.clean()

        line = self.line_for(result.stdout, "branch ticket-1.1-nits")
        self.assertTrue(line.startswith("Would delete"), line)
        self.assertIn("#9", line)
        self.assertIn(self.TICKET, line)

        applied = self.clean("--apply")

        self.assertEqual(applied.returncode, 0, applied.stdout + applied.stderr)
        self.assertNotIn("ticket-1.1-nits", self.branches())

    def test_a_ticket_shaped_fix_branch_is_judged_by_its_upstream(self):
        tip = self.fix_round(branch="feat/ticket-1.1-fix1")
        self.gh_merged({self.TICKET: [{"number": 9, "headRefOid": tip, "state": "MERGED"}]})

        result = self.clean("--apply")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("feat/ticket-1.1-fix1", self.branches())
        self.assertIn("#9", self.line_for(result.stdout, "branch feat/ticket-1.1-fix1"))

    def test_a_fix_round_branch_whose_pr_is_open_is_kept(self):
        tip = self.fix_round()
        self.gh_merged({self.TICKET: [{"number": 9, "headRefOid": tip, "state": "OPEN"}]})

        result = self.clean("--apply")

        self.assertIn("ticket-1.1-nits", self.branches())
        line = self.line_for(result.stdout, "branch ticket-1.1-nits")
        self.assertTrue(line.startswith("Keep"), line)
        self.assertIn("#9", line)
        self.assertIn("open", line)

    def test_a_fix_round_branch_with_an_unpushed_commit_is_kept(self):
        self.fix_round(push=False)
        merged_head = self.git("rev-parse", f"origin/{self.TICKET}")
        self.gh_merged({self.TICKET: [{"number": 9, "headRefOid": merged_head,
                                       "state": "MERGED"}]})

        result = self.clean("--apply")

        self.assertIn("ticket-1.1-nits", self.branches())
        line = self.line_for(result.stdout, "branch ticket-1.1-nits")
        self.assertTrue(line.startswith("Keep"), line)
        self.assertIn("on no remote ref", line)

    def test_a_fix_round_branch_gh_cannot_judge_is_kept_unjudged(self):
        self.fix_round()
        (self.tmp / "bin" / "gh").write_text("#!/bin/sh\necho 'HTTP 502' >&2\nexit 1\n")

        result = self.clean("--check")

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        line = self.line_for(result.stdout, "branch ticket-1.1-nits")
        self.assertTrue(line.startswith("Leftover"), line)
        self.assertIn("unjudged (gh failed)", line)
        self.clean("--apply")
        self.assertIn("ticket-1.1-nits", self.branches())

    def test_a_branch_named_on_a_stop_record_is_listed(self):
        self.git("switch", "-q", "-c", "scratch-merged")
        merged = self.commit(self.repo, "scratch-merged.txt")
        self.git("switch", "-q", "-c", "scratch-open", SPRINT)
        unmerged = self.commit(self.repo, "scratch-open.txt")
        self.git("push", "-q", "origin", "scratch-open")
        self.git("switch", "-q", SPRINT)
        self.git("merge", "-q", "--no-ff", "-m", "merge scratch", "scratch-merged")
        self.git("push", "-q", "origin", SPRINT)
        self.stop_record("scratch-merged", merged)
        self.stop_record("scratch-open", unmerged)

        result = self.clean_without_env_records()

        line = self.line_for(result.stdout, "branch scratch-merged")
        self.assertTrue(line.startswith("Would delete"), line)
        self.assertIn(f"merged into {SPRINT}", line)
        line = self.line_for(result.stdout, "branch scratch-open")
        self.assertTrue(line.startswith("Keep"), line)
        self.assertIn("stop record", line)

        applied = self.clean_without_env_records("--apply")

        self.assertEqual(applied.returncode, 0, applied.stdout + applied.stderr)
        self.assertNotIn("scratch-merged", self.branches())
        self.assertIn("scratch-open", self.branches())

    def test_stop_records_of_the_main_checkout_or_a_long_lived_branch_add_nothing(self):
        self.git("branch", "maintainer-work", SPRINT)
        self.stop_record("maintainer-work", self.git("rev-parse", SPRINT),
                         worktree=str(self.repo))
        self.stop_record("dev", self.git("rev-parse", "dev"))

        result = self.clean_without_env_records()

        self.assertNotIn("maintainer-work", result.stdout)
        self.assertNotIn("branch dev", result.stdout)

    # --- ended owners and unique work (#953, #1022) -------------------------------------------

    def final_stop(self, path):
        """A start and a final SubagentStop record for the agent of the worktree at `path`."""
        records = self.repo / ".agents" / "state" / "agent_records.jsonl"
        records.parent.mkdir(parents=True, exist_ok=True)
        agent = Path(path).name.removeprefix("agent-")
        with records.open("a") as handle:
            for event in ({"event": "start"},
                          {"event": "stop", "outcome": "stopped", "worktree": str(path)}):
                handle.write(json.dumps({"record": "session", "v": 1, "agent_type": "reviewer",
                                         "agent_id": agent, "branch": None, **event}) + "\n")

    def idle(self, path, seconds=2 * 3600):
        """Make the worktree at `path` look unchanged for `seconds`: its directory and the
        index, HEAD and HEAD reflog of its administrative directory."""
        admin = Path(self.git("rev-parse", "--absolute-git-dir", cwd=path))
        for item in (Path(path), admin / "index", admin / "HEAD", admin / "logs" / "HEAD"):
            if item.exists():
                self.age(item, seconds)

    def detached(self, name, commit):
        path = self.repo / ".claude" / "worktrees" / name
        self.git("worktree", "add", "--detach", str(path), commit)
        return path

    @staticmethod
    def numbered(count, edits=()):
        rows = [f"line {number}\n" for number in range(count)]
        for number, text in edits:
            rows[number] = text
        return "".join(rows)

    def assert_gone(self, result, path, *branches):
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(path.exists(), result.stdout)
        self.assertNotIn(path, self.worktrees())
        for branch in branches:
            self.assertNotIn(branch, self.branches())

    def test_a_rebase_onto_a_base_that_edited_the_same_file_holds_no_unique_work(self):
        # #1022: another PR edits the same file first, so the merged blob holds both edits and
        # never the ticket's own: only patch equivalence recognises the work.
        self.write(self.repo, "f.txt", self.numbered(40), "add f.txt")
        path = self.worktree("agent-rb", "worktree-agent-rb")
        own = self.write(path, "f.txt", self.numbered(40, [(30, "ours\n")]), "edit line 30")
        self.write(self.repo, "f.txt", self.numbered(40, [(5, "theirs\n")]), "edit line 5")
        self.replay(own)
        self.final_stop(path)

        dry = self.clean()
        line = self.line_for(dry.stdout, f"worktree {path}")
        self.assertTrue(line.startswith("Would remove"), line)
        self.assertIn("no unique work", line)
        self.assertIn("patch-equivalent", line)
        self.assertIn("a final SubagentStop record for agent id `rb`", line)
        self.assertTrue(self.line_for(dry.stdout, "branch worktree-agent-rb")
                        .startswith("Would delete"))

        self.assert_gone(self.clean("--apply"), path, "worktree-agent-rb")

    def record(self, payload):
        """Append one agent record in the main checkout's records file."""
        records = self.repo / ".agents" / "state" / "agent_records.jsonl"
        records.parent.mkdir(parents=True, exist_ok=True)
        with records.open("a") as handle:
            handle.write(json.dumps(payload) + "\n")

    def turn_markers(self, agent, turns):
        """Create `<agent>-<turn>` markers and return their directory."""
        directory = self.repo / ".agents" / "state" / "turn_budget"
        directory.mkdir(parents=True, exist_ok=True)
        for turn in turns:
            (directory / f"{agent}-{turn}").write_text("")
        return directory

    def pushed_head(self, name):
        """A fresh detached `agent-<name>` worktree at a pushed, unmerged commit.

        The head is on the remote, so it is not unique work, and the directory is new, so
        the idle heuristic does not end the owner. Removal then depends on the records."""
        branch = f"fix/ticket-1.1-{name}"
        self.git("switch", "-q", "-c", branch, SPRINT)
        pushed = self.commit(self.repo, f"{name}.txt")
        self.git("push", "-q", "origin", branch)
        self.git("switch", "-q", SPRINT)
        self.git("branch", "-D", branch)
        return self.detached(f"agent-{name}", pushed)

    def test_a_lead_stop_is_evidence_the_owner_ended(self):
        # #1037: a fresh worktree is not idle, so only the lead_stop can end its owner.
        path = self.pushed_head("ls")
        self.record({"record": "lead_stop", "v": 1, "agent_id": "ls",
                     "agent_type": "implementer", "time": "2026-11-03T12:00:00+00:00",
                     "branch": SPRINT})

        dry = self.clean()

        line = self.line_for(dry.stdout, f"worktree {path}")
        self.assertTrue(line.startswith("Would remove"), line)
        self.assertIn("a lead_stop record for agent id `ls`", line)
        self.assertIn(os.path.join(".agents", "state", "agent_records.jsonl"), line)
        self.assert_gone(self.clean("--apply"), path)

    def test_a_lead_stop_after_a_blocked_stop_ends_the_owner(self):
        path = self.pushed_head("bl")
        self.record({"record": "session", "v": 1, "event": "stop", "outcome": "blocked",
                     "agent_id": "bl", "agent_type": "implementer", "branch": SPRINT})
        self.record({"record": "lead_stop", "v": 1, "agent_id": "bl",
                     "time": "2026-11-03T12:00:00+00:00", "branch": SPRINT})

        line = self.line_for(self.clean().stdout, f"worktree {path}")

        self.assertTrue(line.startswith("Would remove"), line)
        self.assertIn("lead_stop", line)

    def test_a_start_after_a_lead_stop_means_the_owner_has_not_ended(self):
        path = self.pushed_head("rs")
        moment = "2026-11-03T12:00:00+00:00"
        self.record({"record": "lead_stop", "v": 1, "agent_id": "rs", "time": moment,
                     "branch": SPRINT})
        self.record({"record": "session", "v": 1, "event": "start", "agent_id": "rs",
                     "agent_type": "implementer", "time": moment, "branch": SPRINT})

        line = self.line_for(self.clean().stdout, f"worktree {path}")

        self.assertTrue(line.startswith("Keep"), line)
        self.assertNotIn("lead_stop", line)
        self.assertTrue(path.is_dir())

    def test_removing_a_worktree_deletes_only_that_agents_turn_budget_markers(self):
        path = self.pushed_head("mk")
        self.final_stop(path)
        directory = self.turn_markers("mk", (100, 150))
        self.turn_markers("other", (100,))
        (directory / "mk-note").write_text("not a turn")
        (directory / "mkx-100").write_text("a different agent id")

        dry = self.clean()

        self.assertTrue((directory / "mk-100").is_file(), dry.stdout)
        self.assertTrue(self.line_for(dry.stdout, f"worktree {path}").startswith("Would remove"))

        self.assert_gone(self.clean("--apply"), path)
        self.assertFalse((directory / "mk-100").exists())
        self.assertFalse((directory / "mk-150").exists())
        self.assertTrue((directory / "other-100").is_file())
        self.assertTrue((directory / "mk-note").is_file())
        self.assertTrue((directory / "mkx-100").is_file())

    def test_a_symlinked_state_dir_loses_the_markers_the_hook_wrote(self):
        # #1156 AC1: the hook writes through a symlinked TURN_BUDGET_STATE_DIR (it resolves
        # it), so the janitor must delete through the same resolved path.
        real = self.tmp / "markers-real"
        real.mkdir()
        link = self.tmp / "markers-link"
        link.symlink_to(real)
        for turn in (100, 150):
            (real / f"sl-{turn}").write_text("")
        self.env["TURN_BUDGET_STATE_DIR"] = str(link)
        path = self.pushed_head("sl")
        self.final_stop(path)

        result = self.clean("--apply")

        self.assert_gone(result, path)
        self.assertEqual(sorted(os.listdir(real)), [], result.stdout)
        self.assertTrue(link.is_symlink())

    def test_the_janitor_and_the_hook_resolve_a_relative_state_dir_alike(self):
        # #1156 AC2: one resolver, `turn_budget.state_dir`, names the directory for both.
        driver = textwrap.dedent(f'''\
            import sys
            sys.path[:0] = [{str(CLEANER.parent)!r}, {str(REPO_ROOT / ".agents" / "policy")!r}]
            import agents_clean, turn_budget
            janitor = agents_clean.turn_budget_directory({str(self.repo)!r})
            hook = turn_budget.state_dir({str(self.repo)!r})
            assert str(janitor) == str(hook), (janitor, hook)
            print(janitor)
        ''')
        env = dict(self.env, TURN_BUDGET_STATE_DIR="relative-markers")

        result = subprocess.run([sys.executable, "-c", driver], cwd=self.tmp, env=env,
                                capture_output=True, text=True, check=False)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(),
                         str((self.tmp / "relative-markers").resolve()))

    def test_a_removal_without_the_turn_budget_module_is_no_failure(self):
        # #1156 AC3: a copy with `scripts/lib` only (sprint preflight, #1070) still removes
        # the worktree, reports no failure, and deletes no marker.
        tool = self.tmp / "tool" / "scripts"
        shutil.copytree(CLEANER.parent / "lib", tool / "lib")
        shutil.copy(CLEANER, tool / "agents_clean.py")
        # The integrity check alone: without it the copy keeps every worktree (#1748).
        (tool.parent / ".agents" / "policy").mkdir(parents=True)
        shutil.copy(POLICY_DIR / "integrity.py", tool.parent / ".agents" / "policy")
        path = self.pushed_head("nm")
        self.final_stop(path)
        directory = self.turn_markers("nm", (100,))

        result = subprocess.run([sys.executable, str(tool / "agents_clean.py"), "--apply"],
                                cwd=self.repo, env=self.env, capture_output=True, text=True,
                                check=False)

        self.assert_gone(result, path)
        self.assertNotIn("Failed", result.stdout)
        self.assertNotIn("Traceback", result.stderr)
        self.assertTrue((directory / "nm-100").is_file())

    def test_a_copy_without_the_integrity_check_keeps_the_worktree(self):
        # #1748: git runs in no worktree the integrity check has not judged.
        tool = self.tmp / "tool" / "scripts"
        shutil.copytree(CLEANER.parent / "lib", tool / "lib")
        shutil.copy(CLEANER, tool / "agents_clean.py")
        path = self.pushed_head("nm")
        self.final_stop(path)

        result = subprocess.run([sys.executable, str(tool / "agents_clean.py"), "--apply"],
                                cwd=self.repo, env=self.env, capture_output=True, text=True,
                                check=False)

        self.assertTrue(path.exists(), result.stdout)
        self.assertIn("integrity check", self.line_for(result.stdout, f"worktree {path}"))
        self.assertNotIn("Traceback", result.stderr)

    def test_the_markers_of_an_ended_agent_without_a_worktree_are_deleted(self):
        # #1156 AC4: the runtime removed the agent's unchanged worktree itself, so only the
        # sweep sees its markers; a final stop or a lead_stop ends the agent.
        self.record({"record": "session", "v": 1, "event": "start", "agent_id": "gs"})
        self.record({"record": "session", "v": 1, "event": "stop", "outcome": "stopped",
                     "agent_id": "gs"})
        self.record({"record": "session", "v": 1, "event": "start", "agent_id": "gl"})
        self.record({"record": "lead_stop", "v": 1, "agent_id": "gl",
                     "time": "2026-12-17T12:00:00+00:00", "branch": SPRINT})
        directory = self.turn_markers("gs", (100, 150))
        self.turn_markers("gl", (90,))

        result = self.clean("--apply")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(sorted(os.listdir(directory)), [], result.stdout)
        line = self.line_for(result.stdout, "markers of ended agent gs")
        self.assertTrue(line.startswith("Removed"), line)
        self.assertIn("gs-100, gs-150", line)
        line = self.line_for(result.stdout, "markers of ended agent gl")
        self.assertTrue(line.startswith("Removed"), line)
        self.assertIn("lead_stop", line)

    def test_the_markers_of_an_agent_that_may_still_run_are_kept(self):
        # #1156 AC5: a kept worktree, a last start, a blocked stop, or no record keeps them.
        path = self.pushed_head("wt")
        (path / "scratch.txt").write_text("work in progress\n")
        self.final_stop(path)
        self.record({"record": "session", "v": 1, "event": "stop", "outcome": "stopped",
                     "agent_id": "rn"})
        self.record({"record": "session", "v": 1, "event": "start", "agent_id": "rn"})
        self.record({"record": "session", "v": 1, "event": "stop", "outcome": "blocked",
                     "agent_id": "bk"})
        directory = self.turn_markers("wt", (100,))
        for agent in ("rn", "bk", "nr"):
            self.turn_markers(agent, (100,))

        result = self.clean("--apply")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(path.is_dir())
        self.assertEqual(sorted(os.listdir(directory)),
                         ["bk-100", "nr-100", "rn-100", "wt-100"], result.stdout)
        self.assertNotIn("markers of ended agent", result.stdout)
        self.assertIn("has a worktree", self.line_for(result.stdout, "markers of agent wt"))
        for agent in ("rn", "bk", "nr"):
            line = self.line_for(result.stdout, f"markers of agent {agent}")
            self.assertTrue(line.startswith("Keep"), line)
            self.assertIn("may still run", line)

    def test_a_dry_run_only_lists_the_markers_it_would_delete(self):
        # #1156 AC6.
        self.record({"record": "session", "v": 1, "event": "stop", "outcome": "stopped",
                     "agent_id": "dr"})
        directory = self.turn_markers("dr", (100,))

        result = self.clean()

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue((directory / "dr-100").is_file())
        line = self.line_for(result.stdout, "markers of ended agent dr")
        self.assertTrue(line.startswith("Would remove"), line)
        self.assertIn("dr-100", line)
        self.assertIn("remove 1 item(s)", result.stdout)

    def test_a_detached_reviewer_at_a_pull_request_head_is_removed(self):
        ticket = "fix/ticket-1.1-pr"
        self.git("switch", "-q", "-c", ticket, SPRINT)
        pushed = self.commit(self.repo, "pr.txt")
        self.git("push", "-q", "origin", ticket)
        only_pull = self.commit(self.repo, "pr-later.txt")
        self.git("switch", "-q", SPRINT)
        self.git("branch", "-D", ticket)
        self.git("update-ref", "refs/pull/7/head", only_pull)
        on_branch = self.detached("agent-rv1", pushed)
        on_pull = self.detached("agent-rv2", only_pull)
        self.sessions(("rv1", ".claude/worktrees/agent-rv1", "handed back"),
                      ("rv2", ".claude/worktrees/agent-rv2", "stopped"))

        dry = self.clean()

        line = self.line_for(dry.stdout, f"worktree {on_branch}")
        self.assertTrue(line.startswith("Would remove"), line)
        self.assertIn(f"its head is on origin/{ticket}", line)
        self.assertIn("recorded as handed back", line)
        line = self.line_for(dry.stdout, f"worktree {on_pull}")
        self.assertTrue(line.startswith("Would remove"), line)
        self.assertIn("refs/pull/7/head", line)
        applied = self.clean("--apply")
        self.assert_gone(applied, on_branch)
        self.assert_gone(applied, on_pull)
        self.assertEqual(self.git("rev-parse", "refs/pull/7/head"), only_pull)

    def test_a_superseded_pull_request_head_is_removed(self):
        # The Reviewer saw the first head; the ticket was rebased onto a moved sprint branch,
        # took a fix round, and merged: the first head is on no ref, its patch is in the base.
        self.write(self.repo, "s.txt", self.numbered(40), "add s.txt")
        path = self.detached("agent-sup", SPRINT)
        first = self.write(path, "s.txt", self.numbered(40, [(30, "first\n")]), "edit s.txt")
        self.write(self.repo, "s.txt", self.numbered(40, [(5, "moved\n")]), "the sprint moves")
        self.replay(first)
        self.commit(self.repo, "fix-round.txt")
        self.final_stop(path)

        result = self.clean("--apply")

        self.assert_gone(result, path)
        self.assertIn("patch-equivalent", self.line_for(result.stdout, f"worktree {path}"))

    @unittest.skipUnless(HAS_PROC, NEEDS_PROC)
    def test_an_idle_unlocked_worktree_with_its_head_on_origin_is_removed(self):
        path = self.worktree("agent-idle2", "worktree-agent-idle2")
        self.commit(path, "idle.txt")
        self.git("push", "-q", "origin", "HEAD:refs/heads/fix/ticket-1.4-idle", cwd=path)
        self.git("fetch", "-q", "origin")
        self.idle(path)

        result = self.clean("--apply")

        self.assert_gone(result, path, "worktree-agent-idle2")
        line = self.line_for(result.stdout, f"worktree {path}")
        self.assertIn("no running session holds it", line)
        self.assertIn("origin/fix/ticket-1.4-idle", line)

    def test_an_ended_worktree_with_local_only_commits_is_kept_and_reported(self):
        path = self.worktree("agent-uq", "worktree-agent-uq")
        unique = self.write(path, "u.txt", "mine\n", "keep this commit")
        self.final_stop(path)

        applied = self.clean("--apply")

        self.assertEqual(applied.returncode, 0, applied.stdout + applied.stderr)
        self.assertTrue(path.exists())
        self.assertIn("worktree-agent-uq", self.branches())
        line = self.line_for(applied.stdout, f"worktree {path}")
        self.assertTrue(line.startswith("Keep"), line)
        self.assertIn("unique work", line)
        self.assertIn(unique[:12], line)
        checked = self.clean("--check")
        self.assertEqual(checked.returncode, 1, checked.stdout + checked.stderr)
        line = self.line_for(checked.stdout, f"worktree {path}")
        self.assertTrue(line.startswith("Leftover"), line)
        self.assertIn(unique[:12], line)
        self.assertIn("keep this commit", line)
        self.assertIn(f"git -C {path} push origin HEAD:refs/heads/", line)

    def test_a_whitespace_only_replay_is_unique_work(self):
        # Verbatim patch ids hash whitespace: a reindented replay is another change.
        path = self.worktree("agent-ws", "worktree-agent-ws")
        self.write(path, "app.py", "def one():\n    return 1\n", "add app.py")
        self.write(self.repo, "app.py", "def one():\n  return 1\n", "add app.py, reindented")
        self.final_stop(path)

        result = self.clean("--apply")

        self.assertTrue(path.exists())
        self.assertIn("unique work", self.line_for(result.stdout, f"worktree {path}"))

    def test_the_same_edit_to_another_copy_of_a_repeated_block_is_unique_work(self):
        # #1032 item 1: patch ids ignore line numbers, so the base's edit of the second copy
        # has the patch id of the worktree's edit of the first; the post-images differ.
        block = "one\ntwo\nthree\ntarget\nfour\nfive\nsix\n"
        middle = "".join(f"middle {number}\n" for number in range(10))
        self.write(self.repo, "r.txt", block + middle + block, "add r.txt")
        path = self.detached("agent-rep", SPRINT)
        edited = block.replace("target", "edited")
        own = self.write(path, "r.txt", edited + middle + block, "edit the first copy")
        self.write(self.repo, "r.txt", block + middle + edited, "edit the second copy")
        self.final_stop(path)

        result = self.clean("--apply")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(path.exists())
        line = self.line_for(result.stdout, f"worktree {path}")
        self.assertTrue(line.startswith("Keep"), line)
        self.assertIn("unique work", line)
        self.assertIn(own[:12], line)

    def clean_with_merge_tree(self, substitute, timeout=None):
        """Run `--apply` in process on a superseded head, whose check reaches
        `replays_to_nothing`, with `git merge-tree` replaced by the command `substitute` and,
        when `timeout` is given, the module's merge-tree timeout set to it (#1130)."""
        self.write(self.repo, "s.txt", self.numbered(40), "add s.txt")
        path = self.detached("agent-mt", SPRINT)
        first = self.write(path, "s.txt", self.numbered(40, [(30, "first\n")]), "edit s.txt")
        self.write(self.repo, "s.txt", self.numbered(40, [(5, "moved\n")]), "the sprint moves")
        self.replay(first)
        self.final_stop(path)
        driver = textwrap.dedent(f'''\
            import subprocess, sys
            sys.path.insert(0, {str(CLEANER.parent)!r})
            import agents_clean
            if {timeout!r} is not None:
                agents_clean.MERGE_TREE_TIMEOUT = {timeout!r}
            real = subprocess.run
            def run(args, *rest, **options):
                if list(args[:2]) == ["git", "merge-tree"]:
                    args = {substitute!r}
                return real(args, *rest, **options)
            agents_clean.subprocess.run = run
            sys.exit(agents_clean.main(["--apply"]))
        ''')
        result = subprocess.run([sys.executable, "-c", driver], cwd=self.repo, env=self.env,
                                capture_output=True, text=True, errors="backslashreplace",
                                check=False)
        return result, path

    def test_merge_tree_stderr_that_is_not_utf8_keeps_the_worktree_with_a_reason(self):
        result, path = self.clean_with_merge_tree(
            [sys.executable, "-c",
             "import sys; sys.stderr.buffer.write(b'bad \\xff byte'); sys.exit(2)"])

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(path.exists())
        line = self.line_for(result.stdout, f"worktree {path}")
        self.assertTrue(line.startswith("Keep"), line)
        self.assertIn("cannot be judged", line)
        self.assertIn("merge-tree", line)
        self.assertIn("bad", line)

    def test_merge_tree_that_does_not_finish_in_time_keeps_the_worktree_with_a_reason(self):
        result, path = self.clean_with_merge_tree(
            [sys.executable, "-c", "import time; time.sleep(5)"], timeout=0.5)

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(path.exists())
        line = self.line_for(result.stdout, f"worktree {path}")
        self.assertTrue(line.startswith("Keep"), line)
        self.assertIn("cannot be judged", line)
        self.assertIn("merge-tree", line)
        self.assertIn("timed out", line)

    def test_a_head_only_on_a_tracking_ref_whose_remote_branch_is_gone_is_unique_work(self):
        # #1032 item 2: `git fetch --prune` would drop origin/<branch>, the only ref holding it.
        gone = "fix/ticket-1.4-gone"
        path = self.worktree("agent-gone", "worktree-agent-gone")
        own = self.commit(path, "gone.txt")
        self.git("push", "-q", "origin", f"HEAD:refs/heads/{gone}", cwd=path)
        self.git("fetch", "-q", "origin")
        self.git("update-ref", "-d", f"refs/heads/{gone}", cwd=self.remote)
        self.assertEqual(self.git("rev-parse", f"origin/{gone}"), own)
        self.final_stop(path)

        result = self.clean("--apply")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(path.exists())
        self.assertIn("worktree-agent-gone", self.branches())
        line = self.line_for(result.stdout, f"worktree {path}")
        self.assertTrue(line.startswith("Keep"), line)
        self.assertIn("unique work", line)
        self.assertIn(own[:12], line)
        self.assertIn(f"origin/{gone}", line)
        self.assertIn("no longer", line)

    def test_a_worktree_whose_head_moves_after_the_plan_is_not_removed(self):
        # #1032 item 3: a commit made on a detached head after the plan is on no other ref.
        ticket = "fix/ticket-1.6-late"
        self.git("switch", "-q", "-c", ticket, SPRINT)
        pushed = self.commit(self.repo, "late.txt")
        self.git("push", "-q", "origin", ticket)
        self.git("switch", "-q", SPRINT)
        self.git("branch", "-D", ticket)
        path = self.detached("agent-late", pushed)
        self.final_stop(path)
        self.assertTrue(self.line_for(self.clean().stdout, f"worktree {path}")
                        .startswith("Would remove"))
        driver = textwrap.dedent(f'''\
            import subprocess, sys
            sys.path.insert(0, {str(CLEANER.parent)!r})
            import agents_clean
            scan = agents_clean.plan
            def plan(current):
                actions = scan(current)
                subprocess.run(["git", "-C", {str(path)!r}, "commit", "-q", "--allow-empty",
                                "-m", "late work"], check=True)
                return actions
            agents_clean.plan = plan
            sys.exit(agents_clean.main(["--apply"]))
        ''')

        result = subprocess.run([sys.executable, "-c", driver], cwd=self.repo, env=self.env,
                                capture_output=True, text=True, check=False)

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertTrue(path.exists())
        self.assertIn(path, self.worktrees())
        late = self.git("rev-parse", "HEAD", cwd=path)
        self.assertNotEqual(late, pushed)
        line = self.line_for(result.stdout, f"worktree {path}")
        self.assertTrue(line.startswith("Keep"), line)
        self.assertIn("moved", line)
        self.assertIn(late[:12], line)

    def assert_idle_fallback_named(self):
        """Each owner line that falls back to the idle heuristic names the unreadable records
        file: an idle worktree with its head on origin, and one that changed recently."""
        idle = self.worktree("agent-idle3", "worktree-agent-idle3")
        self.commit(idle, "idle3.txt")
        self.git("push", "-q", "origin", "HEAD:refs/heads/fix/ticket-1.7-idle", cwd=idle)
        self.git("fetch", "-q", "origin")
        self.idle(idle)
        fresh = self.worktree("agent-fresh3", "worktree-agent-fresh3")
        self.commit(fresh, "fresh3.txt")

        result = self.clean_without_env_records("--apply")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assert_gone(result, idle, "worktree-agent-idle3")
        line = self.line_for(result.stdout, f"worktree {idle}")
        self.assertIn("no running session holds it", line)
        self.assertIn("agent_records.jsonl cannot be read", line)
        self.assertIn("idle heuristic", line)
        self.assertTrue(fresh.exists())
        line = self.line_for(result.stdout, f"worktree {fresh}")
        self.assertTrue(line.startswith("Keep"), line)
        self.assertIn("changed less than an hour ago", line)
        self.assertIn("agent_records.jsonl cannot be read", line)

    @unittest.skipUnless(HAS_PROC, NEEDS_PROC)
    def test_a_records_path_that_is_no_file_is_named_on_each_idle_fallback(self):
        # #1032 item 5: the owner check fell back to the idle heuristic without saying so.
        (self.repo / ".agents" / "state" / "agent_records.jsonl").mkdir(parents=True)
        self.assert_idle_fallback_named()

    @unittest.skipUnless(HAS_PROC, NEEDS_PROC)
    @unittest.skipIf(os.geteuid() == 0, "root reads a file without read permission")
    def test_a_records_file_without_read_permission_is_named_on_each_idle_fallback(self):
        records = self.repo / ".agents" / "state" / "agent_records.jsonl"
        records.parent.mkdir(parents=True)
        records.write_text("")
        records.chmod(0)
        self.addCleanup(records.chmod, 0o644)
        self.assert_idle_fallback_named()

    @unittest.skipUnless(HAS_PROC, NEEDS_PROC)
    def test_a_missing_records_file_is_no_fallback_to_name(self):
        idle = self.worktree("agent-idle4", "worktree-agent-idle4")
        self.commit(idle, "idle4.txt")
        self.git("push", "-q", "origin", "HEAD:refs/heads/fix/ticket-1.8-idle", cwd=idle)
        self.git("fetch", "-q", "origin")
        self.idle(idle)

        result = self.clean_without_env_records()

        line = self.line_for(result.stdout, f"worktree {idle}")
        self.assertIn("no running session holds it", line)
        self.assertNotIn("cannot be read", line)

    def test_a_branch_only_on_a_tracking_ref_whose_remote_branch_is_gone_is_kept(self):
        gone = "fix/ticket-1.5-gone"
        self.git("switch", "-q", "-c", gone, SPRINT)
        own = self.commit(self.repo, "gone-branch.txt")
        self.git("push", "-q", "origin", gone)
        self.git("switch", "-q", SPRINT)
        self.git("update-ref", "-d", f"refs/heads/{gone}", cwd=self.remote)

        result = self.clean("--apply")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(gone, self.branches())
        line = self.line_for(result.stdout, f"branch {gone}")
        self.assertTrue(line.startswith("Keep"), line)
        self.assertIn(own[:12], line)

    @unittest.skipUnless(HAS_PROC, NEEDS_PROC)
    def test_a_worktree_with_a_process_inside_belongs_to_a_running_agent(self):
        path = self.worktree("agent-busy", "worktree-agent-busy")
        self.write(path, "b.txt", "busy\n", "work in progress")
        self.idle(path)
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"],
                                 cwd=path)
        self.addCleanup(child.wait)
        self.addCleanup(child.terminate)

        checked = self.clean("--check")

        self.assertEqual(checked.returncode, 0, checked.stdout + checked.stderr)
        line = self.line_for(self.clean("--apply").stdout, f"worktree {path}")
        self.assertTrue(line.startswith("Keep"), line)
        self.assertIn(f"process {child.pid}", line)
        self.assertTrue(path.exists())

    def test_a_running_agent_that_changed_its_worktree_recently_is_no_leftover(self):
        path = self.worktree("agent-fresh", "worktree-agent-fresh")
        self.write(path, "f.txt", "fresh\n", "first commit")
        self.age(path, 2 * 3600)  # its directory is old, but its index just changed

        checked = self.clean("--check")

        self.assertEqual(checked.returncode, 0, checked.stdout + checked.stderr)
        self.clean("--apply")
        self.assertTrue(path.exists())

    def test_work_too_large_to_compare_cannot_be_judged_and_is_a_leftover(self):
        self.write(self.repo, "f.txt", self.numbered(40), "add f.txt")
        path = self.worktree("agent-big", "worktree-agent-big")
        own = self.write(path, "f.txt", self.numbered(40, [(30, "ours\n")]), "edit line 30")
        self.write(self.repo, "f.txt", self.numbered(40, [(5, "theirs\n")]), "edit line 5")
        self.replay(own)
        self.final_stop(path)
        driver = textwrap.dedent(f'''\
            import sys
            sys.path.insert(0, {str(CLEANER.parent)!r})
            import agents_clean
            agents_clean.MAX_PATCH_COMMITS = 1
            sys.exit(agents_clean.main(sys.argv[1:]))
        ''')

        result = subprocess.run([sys.executable, "-c", driver, "--check"], cwd=self.repo,
                                env=self.env, capture_output=True, text=True, check=False)

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        line = self.line_for(result.stdout, f"worktree {path}")
        self.assertTrue(line.startswith("Leftover"), line)
        self.assertIn("cannot be judged", line)
        self.assertIn("more than 1 commits", line)
        self.assertTrue(path.exists())

    def side_branch(self, branch, start, name, merge_into=None):
        """`branch` from `start` with one commit, merged with --no-ff into `merge_into`."""
        self.git("switch", "-q", "-c", branch, start)
        self.commit(self.repo, name)
        if merge_into:
            self.git("switch", "-q", merge_into)
            self.git("merge", "-q", "--no-ff", "-m", f"merge {branch}", branch)
        self.git("switch", "-q", SPRINT)

    def test_merged_changelog_and_release_branches_are_deleted(self):
        changelog, release = "docs/sprint-1-changelog", "chore/release-1.2.0"
        unmerged = "docs/sprint-0-changelog"
        self.side_branch(changelog, SPRINT, "CHANGELOG.md", merge_into=SPRINT)
        self.side_branch(release, "dev", "VERSION", merge_into="dev")
        self.side_branch(unmerged, SPRINT, "NOTES.md")

        dry = self.clean()
        for branch, base in ((changelog, SPRINT), (release, "dev")):
            line = self.line_for(dry.stdout, f"branch {branch}")
            self.assertTrue(line.startswith("Would delete"), line)
            self.assertIn(f"merged into {base}", line)
        applied = self.clean("--apply")

        self.assertEqual(applied.returncode, 0, applied.stdout + applied.stderr)
        self.assertNotIn(changelog, self.branches())
        self.assertNotIn(release, self.branches())
        self.assertIn(unmerged, self.branches())
        self.assertIn("not merged", self.line_for(applied.stdout, f"branch {unmerged}"))

    def test_unmerged_pushed_changelog_and_release_branches_are_kept(self):
        # #1032 item 4: only merged changelog and release branches are deleted, pushed or not.
        changelog, release = "docs/sprint-1-changelog", "chore/release-1.3.0"
        self.side_branch(changelog, SPRINT, "CHANGELOG.md")
        self.side_branch(release, "dev", "VERSION")
        for branch in (changelog, release):
            self.git("push", "-q", "origin", branch)

        applied = self.clean("--apply")

        self.assertEqual(applied.returncode, 0, applied.stdout + applied.stderr)
        for branch in (changelog, release):
            with self.subTest(branch=branch):
                self.assertIn(branch, self.branches())
                line = self.line_for(applied.stdout, f"branch {branch}")
                self.assertTrue(line.startswith("Keep"), line)
                self.assertIn("not merged", line)
                self.assertIn("only once merged", line)

    # --- the fail-closed gate: what no running agent holds is a leftover (#953) ---------------

    NEXT_SPRINT = "feat/sprint-2-next"

    def cut_next_sprint(self, delay=0):
        """Cut the next sprint branch from dev, its reflog `delay` seconds from now."""
        env = dict(self.env)
        self.env["GIT_COMMITTER_DATE"] = f"@{int(time.time()) + delay} +0000"
        try:
            self.git("branch", self.NEXT_SPRINT, "dev")
        finally:
            self.env = env

    def test_an_ended_agent_worktree_with_changes_is_a_leftover(self):
        path = self.worktree("agent-dirty", "worktree-agent-dirty")
        (path / "scratch.txt").write_text("unsaved\n")
        self.final_stop(path)

        checked = self.clean("--check")

        self.assertEqual(checked.returncode, 1, checked.stdout + checked.stderr)
        line = self.line_for(checked.stdout, f"worktree {path}")
        self.assertTrue(line.startswith("Leftover"), line)
        self.assertIn("uncommitted", line)
        self.assertIn("a final SubagentStop record for agent id `dirty`", line)
        self.assertIn("commit and push what it needs", line)
        self.assertIn("created", line)
        self.clean("--apply")
        self.assertTrue((path / "scratch.txt").exists())

    @unittest.skipUnless(HAS_PROC, NEEDS_PROC)
    def test_a_lock_whose_process_no_longer_runs_is_stale(self):
        path, _ = self.ticket("agent-dead", "feat/ticket-1.1-dead", merged=False)
        # This test's own pid with a start time no process has: the session that locked it ended.
        self.git("worktree", "lock", "--reason",
                 f"claude agent agent-dead (pid {os.getpid()} start 1)", str(path))

        checked = self.clean("--check")

        self.assertEqual(checked.returncode, 1, checked.stdout + checked.stderr)
        line = self.line_for(checked.stdout, f"worktree {path}")
        self.assertTrue(line.startswith("Leftover"), line)
        self.assertIn("stale lock", line)
        self.assertIn(f"pid {os.getpid()}", line)
        self.assertIn("no longer runs", line)
        self.assertIn(f"git worktree unlock {path}", line)
        self.assert_still_locked(path)

    def test_a_locked_worktree_older_than_the_current_sprint_branch_is_a_leftover(self):
        path, _ = self.ticket("agent-old2", "feat/ticket-1.1-old2", merged=False)
        self.git("worktree", "lock", str(path))
        self.assertEqual(self.clean("--check").returncode, 0)

        self.cut_next_sprint(delay=3 * 86400)
        checked = self.clean("--check")

        self.assertEqual(checked.returncode, 1, checked.stdout + checked.stderr)
        line = self.line_for(checked.stdout, f"worktree {path}")
        self.assertTrue(line.startswith("Leftover"), line)
        self.assertIn(f"created before {self.NEXT_SPRINT}", line)
        self.assertIn("minutes ago", line)
        self.assertIn(f"git worktree unlock {path}", line)
        self.assert_still_locked(path)

    def test_a_branch_with_unique_work_older_than_the_current_sprint_branch_is_a_leftover(self):
        branch = "feat/ticket-1.6-stale"
        self.git("switch", "-q", "-c", branch, SPRINT)
        unique = self.commit(self.repo, "stale.txt")
        self.git("switch", "-q", SPRINT)
        self.assertEqual(self.clean("--check").returncode, 0)

        self.cut_next_sprint(delay=120)
        checked = self.clean("--check")

        self.assertEqual(checked.returncode, 1, checked.stdout + checked.stderr)
        line = self.line_for(checked.stdout, f"branch {branch}")
        self.assertTrue(line.startswith("Leftover"), line)
        self.assertIn(unique[:12], line)
        self.assertIn(f"created before {self.NEXT_SPRINT}", line)
        self.assertIn(f"git push origin {branch}", line)
        self.clean("--apply")
        self.assertIn(branch, self.branches())


class StaleLockOwnerWordingTest(unittest.TestCase):
    """Every place that says who unlocks a stale lock names the Lead, in one wording (#945)."""

    WORDING = "the Lead runs `git worktree unlock <path>`"
    PLACES = (
        ".agents/decisions/0040-agent-session-lifecycle.md",
        "scripts/agents_clean.py",
        ".agents/skills/agent-delivery/references/9-session-lifecycle.md",
        ".agents/skills/agile-workflow/references/3-sprint-planning-hierarchical-branching.md",
    )

    def text(self, place):
        return " ".join((REPO_ROOT / place).read_text(encoding="utf-8").split())

    def test_each_place_names_the_lead_in_one_wording(self):
        for place in self.PLACES:
            with self.subTest(place=place):
                self.assertIn(self.WORDING, self.text(place).replace("The Lead", "the Lead"))

    def test_no_place_names_the_maintainer_as_the_one_who_unlocks(self):
        for place in self.PLACES:
            with self.subTest(place=place):
                text = self.text(place)
                self.assertNotIn("the maintainer runs `git worktree unlock", text)
                self.assertNotIn("the maintainer runs the `git worktree unlock", text)


class OwnerRuleWordingTest(unittest.TestCase):
    """The script and `agent-delivery` Section 9 state the owner-and-unique-work rule and the
    fail-closed check in one wording (#953)."""

    RULE = ("An ended agent's clean worktree that holds no unique work is removed with its "
            "branches: its agent has ended when a final SubagentStop record names its agent id, "
            "the Lead's Sessions table records it as `handed back` or `stopped`, or no running "
            "session holds it (unlocked, no process inside it, unchanged for an hour), and it "
            "holds no unique work when its head is on a fetched `refs/pull/*` head or on a "
            "remote-tracking ref whose branch the remote still has at a tip that contains it (a "
            "ref whose remote branch is gone or moved off the head, which `git fetch --prune` "
            "drops, does not count), or every commit past its merge base with a base has the "
            "verbatim patch id of a commit of that base and replaying it onto that commit "
            "changes nothing (#1032).")
    CHECK = ("`--check` fails closed: an ended agent's worktree with changes or unique commits, "
             "anything it cannot judge, and any agent worktree or branch that no running agent "
             "holds and that predates the current sprint branch is a leftover, named with its "
             "age, its evidence, and the command that clears it.")
    PLACES = ("scripts/agents_clean.py",
              ".agents/skills/agent-delivery/references/9-session-lifecycle.md")

    def test_each_place_states_the_rule_and_the_check_in_one_wording(self):
        for place in self.PLACES:
            text = " ".join((REPO_ROOT / place).read_text(encoding="utf-8").split())
            for sentence in (self.RULE, self.CHECK):
                with self.subTest(place=place, sentence=sentence[:30]):
                    self.assertIn(sentence, text)


class LauncherWorktreeTest(unittest.TestCase):
    """The launcher's worktrees under `.agents/worktrees/<id>` (`scripts/agent_launch.py`,
    #937 item 4): judged by their launch record and status, and by their head."""

    # The repository fixture and the helpers of AgentsCleanTest, without its tests.
    setUp = AgentsCleanTest.setUp
    use = AgentsCleanTest.use
    build = AgentsCleanTest.build
    git = AgentsCleanTest.git
    commit = AgentsCleanTest.commit
    age = AgentsCleanTest.age
    gh_merged = AgentsCleanTest.gh_merged
    clean = AgentsCleanTest.clean
    worktrees = AgentsCleanTest.worktrees
    line_for = AgentsCleanTest.line_for

    APPLY = "python3 scripts/agents_clean.py --apply"

    def launch(self, launch_id, state="done", record=True, status=True):
        """A launcher worktree detached at the sprint branch, as the launcher creates it, with
        its launch record and status file in the git common directory."""
        path = self.repo / ".agents" / "worktrees" / launch_id
        self.git("worktree", "add", "--detach", str(path), f"origin/{SPRINT}")
        common = self.repo / ".git" / "agents"
        if record:
            common.mkdir(parents=True, exist_ok=True)
            with (common / "launches.jsonl").open("a") as handle:
                handle.write(json.dumps({"id": launch_id, "role": "reviewer", "pr": 7,
                                         "base": SPRINT, "worktree": str(path),
                                         "launcher_pid": 1, "time": "2026-11-27T00:00:00Z"})
                             + "\n")
        if status:
            state_dir = common / "launches" / launch_id
            state_dir.mkdir(parents=True, exist_ok=True)
            (state_dir / "status.json").write_text(json.dumps(
                # This test's own pid with a start time no process has: a supervisor that ended.
                {"id": launch_id, "state": state, "launcher_pid": os.getpid(),
                 "launcher_start": "never"}))
        return path

    @staticmethod
    def own_start():
        stat = Path("/proc/self/stat").read_text()
        return stat[stat.rfind(")") + 2:].split()[19]

    @unittest.skipUnless(HAS_PROC, NEEDS_PROC)
    def test_a_done_launch_at_a_merged_head_is_removed_without_force(self):
        done = self.launch("a" * 16)
        failed = self.launch("b" * 16, state="failed")

        result = self.clean()

        for path, state in ((done, "done"), (failed, "failed")):
            line = self.line_for(result.stdout, f"worktree {path}")
            self.assertTrue(line.startswith("Would remove"), line)
            self.assertIn(f"launch {path.name} is {state}", line)
        applied = self.clean("--apply")
        self.assertEqual(applied.returncode, 0, applied.stdout + applied.stderr)
        self.assertNotIn(done, self.worktrees())
        self.assertNotIn(failed, self.worktrees())
        self.assertFalse(done.exists())

    @unittest.skipUnless(HAS_PROC, NEEDS_PROC)
    def test_a_running_launch_is_kept_and_is_no_leftover(self):
        path = self.launch("c" * 16, state="running")
        status = self.repo / ".git" / "agents" / "launches" / path.name / "status.json"
        status.write_text(json.dumps({"id": path.name, "state": "running",
                                      "launcher_pid": os.getpid(),
                                      "launcher_start": self.own_start()}))

        result = self.clean()
        line = self.line_for(result.stdout, f"worktree {path}")
        self.assertTrue(line.startswith("Keep"), line)
        self.assertIn("still runs", line)
        checked = self.clean("--check")
        self.assertEqual(checked.returncode, 0, checked.stdout + checked.stderr)
        self.clean("--apply")
        self.assertTrue(path.exists())

    @unittest.skipUnless(HAS_PROC, NEEDS_PROC)
    def test_a_running_launch_whose_supervisor_ended_counts_as_ended(self):
        path = self.launch("d" * 16, state="running")

        line = self.line_for(self.clean().stdout, f"worktree {path}")

        self.assertTrue(line.startswith("Would remove"), line)
        self.assertIn("supervisor ended", line)

    @unittest.skipUnless(HAS_PROC, NEEDS_PROC)
    def test_a_running_role_whose_supervisor_ended_keeps_its_worktree(self):
        # The launcher starts the role in a process group of its own, so the role outlives a
        # supervisor killed without writing a result: its worktree stays while the role runs.
        path = self.launch("5" * 16, state="running")
        status = self.repo / ".git" / "agents" / "launches" / path.name / "status.json"
        status.write_text(json.dumps({"id": path.name, "state": "running",
                                      "launcher_pid": os.getpid(), "launcher_start": "never",
                                      "role_pid": os.getpid(), "role_start": self.own_start()}))

        result = self.clean()
        line = self.line_for(result.stdout, f"worktree {path}")
        self.assertTrue(line.startswith("Keep"), line)
        self.assertIn(f"its role (pid {os.getpid()}) still runs", line)
        checked = self.clean("--check")
        self.assertEqual(checked.returncode, 0, checked.stdout + checked.stderr)
        self.clean("--apply")
        self.assertTrue(path.exists())

    @unittest.skipUnless(HAS_PROC, NEEDS_PROC)
    def test_an_ended_launch_with_a_process_inside_its_worktree_is_kept(self):
        failed = self.launch("6" * 16, state="failed")
        orphan = self.launch("7" * 16, state="running")  # supervisor gone, no role recorded
        children = []
        for path in (failed, orphan):
            child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"],
                                     cwd=path)
            self.addCleanup(child.wait)
            self.addCleanup(child.terminate)
            children.append(child)

        result = self.clean()

        for path, child in zip((failed, orphan), children):
            line = self.line_for(result.stdout, f"worktree {path}")
            self.assertTrue(line.startswith("Keep"), line)
            self.assertIn(f"process {child.pid}", line)
            self.assertIn("still runs inside it", line)
        self.clean("--apply")
        self.assertTrue(failed.exists())
        self.assertTrue(orphan.exists())

    def test_a_locked_launcher_worktree_is_kept(self):
        path = self.launch("8" * 16)
        self.git("worktree", "lock", str(path))

        line = self.line_for(self.clean().stdout, f"worktree {path}")

        self.assertTrue(line.startswith("Keep"), line)
        self.assertIn("locked", line)
        self.clean("--apply")
        self.assertTrue(path.exists())

    def test_a_running_launch_without_a_supervisor_start_cannot_be_judged(self):
        path = self.launch("9" * 16, state="running")
        status = self.repo / ".git" / "agents" / "launches" / path.name / "status.json"
        status.write_text(json.dumps({"id": path.name, "state": "running",
                                      "launcher_pid": os.getpid()}))

        line = self.line_for(self.clean().stdout, f"worktree {path}")

        self.assertTrue(line.startswith("Keep"), line)
        self.assertIn("cannot be judged", line)
        self.assertIn("no supervisor start time", line)
        self.clean("--apply")
        self.assertTrue(path.exists())

    def test_a_launcher_worktree_that_cannot_be_judged_is_kept_with_its_reason(self):
        no_record = self.launch("e" * 16, record=False)
        no_status = self.launch("f" * 16, status=False)
        self.age(no_record, 7200)
        self.age(no_status, 7200)

        result = self.clean()
        line = self.line_for(result.stdout, f"worktree {no_record}")
        self.assertTrue(line.startswith("Keep"), line)
        self.assertIn("no launch record", line)
        line = self.line_for(result.stdout, f"worktree {no_status}")
        self.assertTrue(line.startswith("Keep"), line)
        self.assertIn("no status", line)
        self.clean("--apply")
        self.assertTrue(no_record.exists())
        self.assertTrue(no_status.exists())

    def test_a_new_launcher_worktree_without_a_record_may_be_starting(self):
        path = self.launch("0" * 16, record=False, status=False)

        result = self.clean("--check")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        line = self.line_for(self.clean().stdout, f"worktree {path}")
        self.assertTrue(line.startswith("Keep"), line)
        self.assertIn("starting", line)

    @unittest.skipUnless(HAS_PROC, NEEDS_PROC)
    def test_a_done_launch_with_unmerged_commits_or_changes_is_kept(self):
        unmerged = self.launch("1" * 16)
        self.commit(unmerged, "review-note.txt")
        dirty = self.launch("2" * 16)
        (dirty / "scratch.txt").write_text("x\n")

        result = self.clean()

        line = self.line_for(result.stdout, f"worktree {unmerged}")
        self.assertTrue(line.startswith("Keep"), line)
        self.assertIn("not merged", line)
        line = self.line_for(result.stdout, f"worktree {dirty}")
        self.assertTrue(line.startswith("Keep"), line)
        self.assertIn("uncommitted", line)

    @unittest.skipUnless(HAS_PROC, NEEDS_PROC)
    def test_check_counts_a_removable_launcher_worktree_with_the_command(self):
        path = self.launch("3" * 16)

        result = self.clean("--check")

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        line = self.line_for(result.stdout, f"worktree {path}")
        self.assertTrue(line.startswith("Leftover"), line)
        self.assertIn(self.APPLY, line)
        self.assertTrue(path.exists())

    def test_check_names_an_unjudged_launcher_worktree_with_how_to_clear_it(self):
        path = self.launch("4" * 16, record=False)
        self.age(path, 7200)

        result = self.clean("--check")

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        line = self.line_for(result.stdout, f"worktree {path}")
        self.assertTrue(line.startswith("Leftover"), line)
        self.assertIn(f"git worktree remove {path}", line)


class JanitorWithoutProcTest(unittest.TestCase):
    """Without /proc (macOS; here PROC at a missing directory) the janitor reads whether a
    launcher, a role, or a lock's owner runs through the shared reader's ps (#1217, AC2). An
    unknown answer (no ps, a ps failure or timeout) stays unknown, never "not running"."""

    PS = shutil.which("ps", path=os.pathsep.join(("/bin", "/usr/bin")))

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.cleaner = load_cleaner()
        self.cleaner.PROC = str(Path(temp.name) / "no-proc")
        policy_dir = str(REPO_ROOT / ".agents" / "policy")
        sys.path.insert(0, policy_dir)
        self.addCleanup(sys.path.remove, policy_dir)
        import process_liveness
        self.liveness = process_liveness

    def sleeper(self):
        process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)
        return process

    def ended(self):
        process = subprocess.Popen([sys.executable, "-c", "pass"])
        process.wait()
        return process.pid

    def no_ps(self):
        return mock.patch.object(self.liveness.shutil, "which", return_value=None)

    def test_a_running_process_is_read_through_ps(self):
        if not self.PS:
            self.skipTest("needs the system ps in /bin or /usr/bin")
        process = self.sleeper()
        start = self.liveness.ps_fields(process.pid)[2]
        self.assertIs(self.cleaner.process_runs(process.pid, start), True)
        self.assertIs(self.cleaner.process_runs(str(process.pid), start), True)
        self.assertIs(self.cleaner.process_runs(process.pid, "Thu Jan 1 00:00:00 1970"), False)
        self.assertIs(self.cleaner.process_runs(self.ended(), start), False)

    def test_a_ps_that_cannot_tell_is_unknown(self):
        timeout = subprocess.TimeoutExpired(["ps"], 10)
        failing = subprocess.CompletedProcess(["ps"], 2, stdout="", stderr="")
        for name, patches in (
                ("no ps", (self.no_ps(),)),
                ("timeout", (mock.patch.object(self.liveness.shutil, "which",
                                               return_value="/bin/ps"),
                             mock.patch.object(self.liveness.subprocess, "run",
                                               side_effect=timeout))),
                ("error exit", (mock.patch.object(self.liveness.shutil, "which",
                                                  return_value="/bin/ps"),
                                mock.patch.object(self.liveness.subprocess, "run",
                                                  return_value=failing)))):
            with self.subTest(ps=name):
                for patch in patches:
                    patch.start()
                try:
                    self.assertIsNone(self.cleaner.process_runs(os.getpid(), "start"))
                finally:
                    for patch in patches:
                        patch.stop()

    def test_a_proc_start_cannot_be_compared_with_ps(self):
        # A lock reason's `start S` is a /proc tick count; without /proc ps gives no ticks, so
        # a running pid is unknown (its lock is not stale), and only a gone one is not running.
        if not self.PS:
            self.skipTest("needs the system ps in /bin or /usr/bin")
        self.assertIsNone(self.cleaner.process_runs(str(os.getpid()), "1"))
        self.assertIs(self.cleaner.process_runs(str(self.ended()), "1"), False)
        entry = {"path": "/tmp/agent-x", "lock_reason": f"claude (pid {os.getpid()} start 1)",
                 "branch": None, "head": "0" * 40}
        with mock.patch.object(self.cleaner, "merged", return_value=(False, "")):
            self.assertIsNone(self.cleaner.stale_lock(entry, {}, {}))

    def test_an_unknown_role_is_never_judged_ended(self):
        with mock.patch.object(self.cleaner, "process_runs", return_value=None), \
                mock.patch.object(self.cleaner, "lingering_processes", return_value=[]):
            ended, why, leftover = self.cleaner.role_activity(
                "/tmp/w", {"role_pid": 4242, "role_start": "s"}, "launch x is done", "inspect")
        self.assertIsNone(ended)
        self.assertIn("cannot be judged", why)
        self.assertIn("role (pid 4242)", why)
        self.assertEqual(leftover, "inspect")

    def test_an_unknown_supervisor_cannot_be_judged(self):
        with tempfile.TemporaryDirectory() as temp:
            launch_id = "a" * 16
            path = os.path.realpath(os.path.join(temp, launch_id))
            state = Path(temp, "agents", "launches", launch_id)
            state.mkdir(parents=True)
            (state / "status.json").write_text(json.dumps(
                {"state": "running", "launcher_pid": 4242, "launcher_start": "s"}))
            with self.no_ps():
                ended, why, _ = self.cleaner.launch_state(
                    path, {launch_id: {"worktree": path}}, temp, time.time())
        self.assertIsNone(ended)
        self.assertIn("cannot be judged", why)
        self.assertIn("supervisor", why)


def skip_reason(test):
    """Why `test` skips (its class or its method), or None when it runs."""
    for owner in (type(test), getattr(type(test), test._testMethodName)):
        if getattr(owner, "__unittest_skip__", False):
            return owner.__unittest_skip_why__
    return None


# It re-runs AgentsCleanTest and LauncherWorktreeTest in full: the slow tier (#1615).
@slow
class MacOSRunnerTest(unittest.TestCase):
    """The janitor's tests under both conditions of a macOS runner, faked on Linux (#1349): no
    /proc (the process guard's root at a missing directory, and the shared liveness reader on ps,
    as #1217 reads processes there), and the temporary directory reached through a symlink (on
    macOS `/var` is a symlink to `/private/var`). A test that needs /proc skips, naming it, and
    every other test of the repository fixture runs and passes."""

    CLASSES = ("AgentsCleanTest", "LauncherWorktreeTest")
    # The tests the macOS runner failed with: each needs the /proc idle judgement.
    FAILED_ON_MACOS = (
        "AgentsCleanTest.test_a_missing_records_file_is_no_fallback_to_name",
        "AgentsCleanTest.test_an_idle_unlocked_worktree_with_its_head_on_origin_is_removed",
        "AgentsCleanTest.test_a_records_file_without_read_permission_is_named_on_each_idle_"
        "fallback",
        "AgentsCleanTest.test_a_records_path_that_is_no_file_is_named_on_each_idle_fallback",
        "LauncherWorktreeTest.test_a_done_launch_at_a_merged_head_is_removed_without_force",
        "LauncherWorktreeTest.test_a_done_launch_with_unmerged_commits_or_changes_is_kept",
        "LauncherWorktreeTest.test_check_counts_a_removable_launcher_worktree_with_the_command")

    def test_on_a_macos_runner_only_proc_tests_skip_and_the_others_pass(self):
        self.maxDiff = None  # name every test that fails
        with tempfile.TemporaryDirectory() as temp:
            real, linked = Path(temp) / "real", Path(temp) / "linked"
            real.mkdir()
            linked.symlink_to(real, target_is_directory=True)
            with mock.patch.object(session_guard, "PROC", Path(temp) / "no-proc"), \
                    mock.patch.object(process_liveness, "has_proc", return_value=False), \
                    mock.patch.object(tempfile, "tempdir", str(linked)):
                spec = importlib.util.spec_from_file_location("agents_clean_tests_on_macos",
                                                              __file__)
                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)
                loader = unittest.TestLoader()
                suite = unittest.TestSuite(loader.loadTestsFromTestCase(getattr(module, name))
                                           for name in self.CLASSES)
                result = unittest.TestResult()
                suite.run(result)
        self.assertEqual([test.id() for test, _ in result.failures + result.errors], [])
        skipped = {".".join(test.id().split(".")[-2:]): reason for test, reason in result.skipped}
        for name in self.FAILED_ON_MACOS:
            with self.subTest(name):
                self.assertIn("/proc", skipped.get(name, "runs"))
        here = {".".join(test.id().split(".")[-2:]): skip_reason(test)
                for name in self.CLASSES
                for test in unittest.TestLoader().loadTestsFromTestCase(globals()[name])}
        for name, reason in skipped.items():
            with self.subTest(name):
                # Only for /proc, or for a reason that skips it on this host too.
                self.assertTrue("/proc" in reason or reason == here[name], reason)
        self.assertGreater(result.testsRun - len(skipped), len(skipped))


def load_cleaner():
    """agents_clean as a module of this process, for the sprint cleanup library (#1494)."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("agents_clean_under_test", CLEANER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


SPRINT_HEAD = "feat/sprint-88-ci-cleanup"


def merged_pull(number, head, sha, state="MERGED", base=SPRINT_HEAD):
    return {"number": number, "headRefName": head, "headRefOid": sha, "baseRefName": base,
            "state": state}


class FakeReads:
    """The GitHub and git reads of a cleanup run, without network: the merged PRs into the
    sprint branch, the open PRs, and origin's tip of each branch (None: origin has none)."""

    def __init__(self, merged, tips, open_pulls=(), problems=None):
        self.merged, self.tips, self.open = list(merged), dict(tips), list(open_pulls)
        self.problems = dict(problems or {})
        self.calls = []

    def merged_into(self, base):
        self.calls.append(("merged_into", base))
        return list(self.merged)

    def open_pulls(self):
        self.calls.append(("open_pulls",))
        return list(self.open)

    def remote_tip(self, branch):
        self.calls.append(("remote_tip", branch))
        if branch in self.problems:
            return None, self.problems[branch]
        return self.tips.get(branch), None


class FakePush:
    """The leased delete push: records each (branch, tip) and deletes the branch from the
    fake origin, unless `refuse` names it with git's message for the refusal."""

    def __init__(self, reads, refuse=None, move=None):
        self.reads, self.refuse, self.move = reads, dict(refuse or {}), dict(move or {})
        self.pushes = []

    def __call__(self, branch, tip):
        self.pushes.append((branch, tip))
        if branch in self.move:
            self.reads.tips[branch] = self.move[branch]
            return " ! [rejected]        (stale info)"
        if branch in self.refuse:
            return self.refuse[branch]
        if self.reads.tips.get(branch) != tip:
            return " ! [rejected]        (stale info)"
        self.reads.tips.pop(branch, None)
        return None


class SprintCleanupTest(unittest.TestCase):
    """The library a CI job calls when a sprint PR merges (#1494): it chooses the refs the
    sprint merged, proves each delete safe, deletes each with one leased push, and records it.
    The reads and the push are injected, so no test needs the network."""

    TICKET = "feat/ticket-88.1-ci-branch-cleanup"
    LETTERED = "feat/ticket-88.1b-ci-cleanup-workflow"
    OTHER = "fix/ticket-88.2-sprint-pr-checks"
    CHANGELOG = "docs/sprint-88-changelog"
    SHAS = {TICKET: "1" * 40, LETTERED: "2" * 40, OTHER: "3" * 40, CHANGELOG: "4" * 40,
            SPRINT_HEAD: "5" * 40}
    SPRINT_PR = {"number": 100, "headRefName": SPRINT_HEAD, "headRefOid": "5" * 40,
                 "baseRefName": "dev", "state": "MERGED"}

    @classmethod
    def setUpClass(cls):
        cls.cleaner = load_cleaner()

    def reads(self, tips=None, merged=None, **kwargs):
        merged = merged if merged is not None else [
            merged_pull(1, self.TICKET, self.SHAS[self.TICKET]),
            merged_pull(2, self.LETTERED, self.SHAS[self.LETTERED]),
            merged_pull(3, self.OTHER, self.SHAS[self.OTHER]),
            merged_pull(4, self.CHANGELOG, self.SHAS[self.CHANGELOG])]
        return FakeReads(merged, self.SHAS if tips is None else tips, **kwargs)

    def by_branch(self, entries):
        return {entry["branch"]: entry for entry in entries}

    # AC1: the refs a merged sprint PR cleans.
    def test_a_merged_sprint_pr_chooses_each_merged_head_and_its_sprint_branch(self):
        plan = self.cleaner.sprint_cleanup_plan(self.SPRINT_PR, self.reads())

        self.assertEqual([entry["branch"] for entry in plan],
                         [self.CHANGELOG, self.TICKET, self.LETTERED, self.OTHER, SPRINT_HEAD])
        for entry in plan:
            with self.subTest(branch=entry["branch"]):
                self.assertEqual(entry["outcome"], "delete", entry)
                self.assertEqual(entry["sha"], self.SHAS[entry["branch"]])
        self.assertEqual(self.by_branch(plan)[SPRINT_HEAD]["pr"], 100)
        self.assertEqual(self.by_branch(plan)[self.LETTERED]["pr"], 2)

    def test_the_merged_heads_are_read_from_the_prs_into_the_sprint_branch(self):
        reads = self.reads()

        self.cleaner.sprint_cleanup_plan(self.SPRINT_PR, reads)

        self.assertIn(("merged_into", SPRINT_HEAD), reads.calls)

    def test_each_chosen_ref_is_deleted_with_one_leased_push_on_its_tip(self):
        reads = self.reads()
        push = FakePush(reads)

        status, results, _ = self.cleaner.clean_merged_sprint(self.SPRINT_PR, reads, push=push)

        self.assertEqual(status, 0)
        self.assertEqual(sorted(push.pushes), sorted(self.SHAS.items()))
        self.assertEqual({entry["outcome"] for entry in results}, {"deleted"})
        self.assertEqual(reads.tips, {})

    def test_the_hand_command_of_each_ref_is_its_leased_delete(self):
        self.assertEqual(self.cleaner.leased_delete(self.TICKET, "1" * 40),
                         ["git", "push", f"--force-with-lease=refs/heads/{self.TICKET}:"
                          + "1" * 40, "origin", "--delete", self.TICKET])

    def test_a_head_that_moved_off_its_merged_pr_is_kept_and_named(self):
        moved = "9" * 40
        reads = self.reads(tips=dict(self.SHAS, **{self.OTHER: moved}))
        push = FakePush(reads)

        status, results, _ = self.cleaner.clean_merged_sprint(self.SPRINT_PR, reads, push=push)

        entry = self.by_branch(results)[self.OTHER]
        self.assertEqual(entry["outcome"], "kept")
        self.assertIn(moved[:12], entry["why"])
        self.assertIn("#3", entry["why"])
        self.assertNotIn(self.OTHER, [branch for branch, _ in push.pushes])
        self.assertEqual(status, 0)

    def test_a_sprint_branch_that_moved_after_its_pr_merged_is_kept(self):
        reads = self.reads(tips=dict(self.SHAS, **{SPRINT_HEAD: "8" * 40}))

        plan = self.cleaner.sprint_cleanup_plan(self.SPRINT_PR, reads)

        entry = self.by_branch(plan)[SPRINT_HEAD]
        self.assertEqual(entry["outcome"], "kept")
        self.assertIn("#100", entry["why"])

    def test_a_head_reused_after_a_merge_is_leased_on_the_merged_pr_its_tip_heads(self):
        merged = [merged_pull(1, self.TICKET, "6" * 40), merged_pull(7, self.TICKET, "1" * 40)]
        reads = self.reads(merged=merged)

        entry = self.by_branch(self.cleaner.sprint_cleanup_plan(self.SPRINT_PR, reads))[
            self.TICKET]

        self.assertEqual((entry["outcome"], entry["sha"], entry["pr"]), ("delete", "1" * 40, 7))

    def test_a_head_that_moves_before_its_push_is_kept_by_the_lease(self):
        reads = self.reads()
        push = FakePush(reads, move={self.TICKET: "7" * 40})

        status, results, _ = self.cleaner.clean_merged_sprint(self.SPRINT_PR, reads, push=push)

        entry = self.by_branch(results)[self.TICKET]
        self.assertEqual(entry["outcome"], "kept")
        self.assertIn("7" * 12, entry["why"])
        self.assertEqual(reads.tips[self.TICKET], "7" * 40)
        self.assertEqual(status, 0)

    # AC2: each refusal.
    def test_each_branch_no_cleanup_deletes_is_refused_with_its_reason(self):
        refused = {"main": "long-lived", "dev": "long-lived", "proto/demo": "prototype",
                   "chore/release-v1.2.3": "release", "chore/release-1.2.3": "release",
                   "hotfix/1.2.4-fix-it": "hotfix", "chore/hotfix-1.2.4-into-dev": "hotfix",
                   "feat/patch-fix": "no ticket, changelog or sprint pattern",
                   "worktree-agent-abc": "no ticket, changelog or sprint pattern",
                   "feat/ticket-88.1": "no ticket, changelog or sprint pattern",
                   "docs/sprint-88-changelog-2": "no ticket, changelog or sprint pattern",
                   "": "no ticket, changelog or sprint pattern"}
        for branch, word in refused.items():
            with self.subTest(branch=branch):
                self.assertIn(word, self.cleaner.cleanup_refusal(branch) or "")

    def test_ticket_changelog_and_sprint_branches_pass_the_name_check(self):
        for branch in (self.TICKET, self.LETTERED, self.OTHER, self.CHANGELOG, SPRINT_HEAD,
                       "feat/ticket-2b.1-inserted", "docs/sprint-2b-changelog"):
            with self.subTest(branch=branch):
                self.assertIsNone(self.cleaner.cleanup_refusal(branch))

    def test_a_merged_head_with_a_refused_name_is_kept_named_and_never_pushed(self):
        merged = [merged_pull(1, self.TICKET, self.SHAS[self.TICKET]),
                  merged_pull(5, "dev", "a" * 40), merged_pull(6, "feat/patch-fix", "b" * 40),
                  merged_pull(7, "chore/release-v1.2.3", "c" * 40)]
        tips = dict(self.SHAS, **{"dev": "a" * 40, "feat/patch-fix": "b" * 40,
                                  "chore/release-v1.2.3": "c" * 40})
        reads = self.reads(tips=tips, merged=merged)
        push = FakePush(reads)

        status, results, _ = self.cleaner.clean_merged_sprint(self.SPRINT_PR, reads, push=push)

        entries = self.by_branch(results)
        for branch in ("dev", "feat/patch-fix", "chore/release-v1.2.3"):
            with self.subTest(branch=branch):
                self.assertEqual(entries[branch]["outcome"], "kept")
                self.assertEqual(entries[branch]["why"], self.cleaner.cleanup_refusal(branch))
                self.assertNotIn(("remote_tip", branch), reads.calls)
        self.assertEqual(sorted(branch for branch, _ in push.pushes),
                         sorted([self.TICKET, SPRINT_HEAD]))
        self.assertEqual(status, 0)

    def test_a_head_an_open_pr_uses_is_kept_and_names_that_pr(self):
        reads = self.reads(open_pulls=[{"number": 9, "headRefName": self.TICKET,
                                        "baseRefName": SPRINT_HEAD}])

        entry = self.by_branch(self.cleaner.sprint_cleanup_plan(self.SPRINT_PR, reads))[
            self.TICKET]

        self.assertEqual(entry["outcome"], "kept")
        self.assertIn("open PR #9 (head)", entry["why"])

    def test_a_sprint_branch_an_open_pr_targets_is_kept_and_names_that_pr(self):
        reads = self.reads(open_pulls=[{"number": 10, "headRefName": "feat/ticket-88.4-late",
                                        "baseRefName": SPRINT_HEAD}])

        plan = self.by_branch(self.cleaner.sprint_cleanup_plan(self.SPRINT_PR, reads))

        self.assertEqual(plan[SPRINT_HEAD]["outcome"], "kept")
        self.assertIn("open PR #10 (base)", plan[SPRINT_HEAD]["why"])
        self.assertEqual(plan[self.TICKET]["outcome"], "delete")

    def test_a_pr_whose_head_is_not_a_sprint_branch_cleans_nothing(self):
        for head in ("dev", "main", "proto/demo", self.TICKET, "chore/release-v1.2.3"):
            with self.subTest(head=head):
                reads = self.reads()
                with self.assertRaisesRegex(self.cleaner.CleanError, "not a sprint branch"):
                    self.cleaner.sprint_cleanup_plan(dict(self.SPRINT_PR, headRefName=head),
                                                     reads)
                self.assertEqual(reads.calls, [])

    def test_a_sprint_pr_that_did_not_merge_cleans_nothing(self):
        reads = self.reads()

        with self.assertRaisesRegex(self.cleaner.CleanError, "did not merge"):
            self.cleaner.sprint_cleanup_plan(dict(self.SPRINT_PR, state="CLOSED"), reads)
        self.assertEqual(reads.calls, [])

    def test_a_head_whose_pr_into_the_sprint_did_not_merge_is_kept(self):
        merged = [merged_pull(1, self.TICKET, self.SHAS[self.TICKET], state="CLOSED")]
        reads = self.reads(merged=merged)

        entry = self.by_branch(self.cleaner.sprint_cleanup_plan(self.SPRINT_PR, reads))[
            self.TICKET]

        self.assertEqual((entry["outcome"], entry["why"]), ("kept", "no merged PR"))

    # AC5: the record and the rerun.
    def record_lines(self, record, start):
        return [line for line in record.splitlines() if line.startswith(start)]

    def test_the_record_lists_each_deleted_ref_with_its_sha_and_restore_command(self):
        merged = [merged_pull(1, self.TICKET, self.SHAS[self.TICKET]),
                  merged_pull(3, self.OTHER, self.SHAS[self.OTHER]),
                  merged_pull(5, "dev", "a" * 40)]
        reads = self.reads(tips=dict(self.SHAS, **{self.OTHER: "9" * 40}), merged=merged)

        status, results, record = self.cleaner.clean_merged_sprint(
            self.SPRINT_PR, reads, push=FakePush(reads))

        self.assertEqual(status, 0)
        for branch in (self.TICKET, SPRINT_HEAD):
            sha = self.SHAS[branch]
            with self.subTest(branch=branch):
                row = self.record_lines(record, f"| `{branch}` |")
                self.assertEqual(len(row), 1, record)
                self.assertIn(f"`{sha}`", row[0])
                self.assertIn(f"`git push origin {sha}:refs/heads/{branch}`", row[0])
                self.assertEqual(self.cleaner.restore_command(branch, sha),
                                 f"git push origin {sha}:refs/heads/{branch}")
        self.assertIn("Restore branch", record)
        kept = self.record_lines(record, f"- `{self.OTHER}`")
        self.assertEqual(len(kept), 1, record)
        self.assertIn("9" * 12, kept[0])
        self.assertIn(self.by_branch(results)[self.OTHER]["why"], kept[0])
        refused = self.record_lines(record, "- `dev`")
        self.assertEqual(refused, [f"- `dev`: {self.cleaner.cleanup_refusal('dev')}"])

    def test_the_record_opens_with_a_marker_naming_the_sprint_branch(self):
        reads = self.reads()

        _, _, record = self.cleaner.clean_merged_sprint(self.SPRINT_PR, reads,
                                                        push=FakePush(reads))

        self.assertEqual(record.splitlines()[0],
                         self.cleaner.CLEANUP_MARKER.format(branch=SPRINT_HEAD))
        self.assertIn("#100", record.splitlines()[1])

    def test_a_ref_already_gone_counts_as_done(self):
        tips = dict(self.SHAS)
        del tips[self.LETTERED]
        reads = self.reads(tips=tips)
        push = FakePush(reads)

        status, results, record = self.cleaner.clean_merged_sprint(self.SPRINT_PR, reads,
                                                                   push=push)

        self.assertEqual(status, 0)
        self.assertEqual(self.by_branch(results)[self.LETTERED]["outcome"], "gone")
        self.assertNotIn(self.LETTERED, [branch for branch, _ in push.pushes])
        self.assertEqual(self.record_lines(record, f"- `{self.LETTERED}`"),
                         [f"- `{self.LETTERED}`: origin no longer has it"])

    def test_a_rerun_deletes_nothing_and_needs_no_second_record(self):
        reads = self.reads()
        push = FakePush(reads)
        _, first, _ = self.cleaner.clean_merged_sprint(self.SPRINT_PR, reads, push=push)
        pushed = list(push.pushes)

        status, again, record = self.cleaner.clean_merged_sprint(self.SPRINT_PR, reads,
                                                                 push=push)

        self.assertTrue(self.cleaner.record_needed(first))
        self.assertEqual(push.pushes, pushed)
        self.assertEqual({entry["outcome"] for entry in again}, {"gone"})
        self.assertEqual(status, 0)
        self.assertFalse(self.cleaner.record_needed(again))
        self.assertNotIn("| `", record)

    def test_a_listing_without_delete_names_each_leased_command_and_deletes_nothing(self):
        reads = self.reads()
        push = FakePush(reads)

        status, results, record = self.cleaner.clean_merged_sprint(
            self.SPRINT_PR, reads, delete=False, push=push)

        self.assertEqual((status, push.pushes), (0, []))
        self.assertEqual({entry["outcome"] for entry in results}, {"delete"})
        self.assertFalse(self.cleaner.record_needed(results))
        for branch, sha in self.SHAS.items():
            with self.subTest(branch=branch):
                command = " ".join(self.cleaner.leased_delete(branch, sha))
                self.assertEqual(self.record_lines(record, f"- `{branch}`"),
                                 [f"- `{branch}`: `{command}`"])

    # AC6: a failed delete fails visibly, swallowing no error.
    REFUSED = " ! [remote rejected] feat/ticket-88.1-ci-branch-cleanup (refusing: ruleset)"

    def test_a_failed_delete_fails_the_run_and_names_the_hand_command(self):
        reads = self.reads()
        push = FakePush(reads, refuse={self.TICKET: self.REFUSED})

        status, results, record = self.cleaner.clean_merged_sprint(self.SPRINT_PR, reads,
                                                                   push=push)

        self.assertEqual(status, 1)
        entries = self.by_branch(results)
        self.assertEqual(entries[self.TICKET]["outcome"], "failed")
        self.assertIn("refusing: ruleset", entries[self.TICKET]["why"])
        for branch in (self.LETTERED, self.OTHER, self.CHANGELOG, SPRINT_HEAD):
            with self.subTest(branch=branch):
                self.assertEqual(entries[branch]["outcome"], "deleted")
        self.assertTrue(self.cleaner.record_needed(results))
        line = self.record_lines(record, f"- `{self.TICKET}`")
        self.assertEqual(len(line), 1, record)
        self.assertIn("refusing: ruleset", line[0])
        self.assertIn(" ".join(self.cleaner.leased_delete(self.TICKET, self.SHAS[self.TICKET])),
                      line[0])
        self.assertIn("Not deleted", record)

    def test_a_failed_delete_whose_origin_cannot_be_read_again_is_a_failure(self):
        reads = self.reads()

        def push(branch, tip):
            reads.problems[branch] = "`git ls-remote` failed: network is unreachable"
            return "fatal: unable to access origin"

        status, results, _ = self.cleaner.clean_merged_sprint(self.SPRINT_PR, reads, push=push)

        self.assertEqual(status, 1)
        for entry in results:
            with self.subTest(branch=entry["branch"]):
                self.assertEqual(entry["outcome"], "failed")
                self.assertIn("unable to access origin", entry["why"])
                self.assertIn("network is unreachable", entry["why"])

    def test_an_origin_read_that_fails_before_the_delete_fails_that_ref(self):
        reads = self.reads(problems={self.TICKET: "`git ls-remote` timed out"})
        push = FakePush(reads)

        status, results, record = self.cleaner.clean_merged_sprint(self.SPRINT_PR, reads,
                                                                   push=push)

        self.assertEqual(status, 1)
        entry = self.by_branch(results)[self.TICKET]
        self.assertEqual(entry["outcome"], "failed")
        self.assertIn("timed out", entry["why"])
        self.assertNotIn(self.TICKET, [branch for branch, _ in push.pushes])
        line = self.record_lines(record, f"- `{self.TICKET}`")
        self.assertIn(" ".join(self.cleaner.leased_delete(self.TICKET, self.SHAS[self.TICKET])),
                      line[0])

    def test_a_failed_read_of_the_merged_prs_raises_and_deletes_nothing(self):
        reads = self.reads()

        def merged_into(base):
            raise self.cleaner.CleanError("`gh pr list` failed (HTTP 502)")

        reads.merged_into = merged_into
        push = FakePush(reads)

        with self.assertRaisesRegex(self.cleaner.CleanError, "HTTP 502"):
            self.cleaner.clean_merged_sprint(self.SPRINT_PR, reads, push=push)
        self.assertEqual(push.pushes, [])


class GitHubReadsTest(unittest.TestCase):
    """The live reads of a sprint cleanup (#1494): `gh pr list` with the token `gh` takes from
    the environment; every failed or incomplete read raises (AC6), so no ref escapes a guard."""

    FIELDS = "number,state,headRefName,headRefOid,baseRefName"

    @classmethod
    def setUpClass(cls):
        cls.cleaner = load_cleaner()

    def reads(self, stdout="[]", returncode=0, stderr="", error=None):
        self.commands = []

        def run(command, **kwargs):
            self.commands.append(command)
            if error:
                raise error
            return subprocess.CompletedProcess(command, returncode, stdout, stderr)

        return self.cleaner.GitHubReads(run=run)

    def test_merged_into_lists_the_merged_prs_into_the_branch(self):
        pulls = [merged_pull(1, "feat/ticket-88.1-x", "1" * 40)]
        reads = self.reads(stdout=json.dumps(pulls))

        self.assertEqual(reads.merged_into(SPRINT_HEAD), pulls)
        self.assertEqual(self.commands, [[
            "gh", "pr", "list", "--base", SPRINT_HEAD, "--state", "merged", "--limit",
            str(self.cleaner.CLEANUP_LIST_LIMIT), "--json", self.FIELDS]])

    def test_open_pulls_lists_every_open_pr(self):
        reads = self.reads()

        self.assertEqual(reads.open_pulls(), [])
        self.assertEqual(self.commands[0][:5], ["gh", "pr", "list", "--state", "open"])

    def test_each_failed_or_incomplete_read_raises(self):
        limit = self.cleaner.CLEANUP_LIST_LIMIT
        cases = {"HTTP 401": self.reads(returncode=1, stderr="HTTP 401: Bad credentials"),
                 "could not run": self.reads(error=FileNotFoundError(2, "No such file")),
                 "no JSON": self.reads(stdout="not json"),
                 "no list": self.reads(stdout="{}"),
                 "cut short": self.reads(stdout=json.dumps([{"number": n}
                                                            for n in range(limit)]))}
        for words, reads in cases.items():
            for read in (lambda: reads.merged_into(SPRINT_HEAD), reads.open_pulls):
                with self.subTest(words=words, read=read):
                    with self.assertRaisesRegex(self.cleaner.CleanError, words):
                        read()


REPOSITORY = "owner/repo"


def pr_event(number=100, head=SPRINT_HEAD, base="dev", merged=True, action="closed",
             sha="5" * 40, body="Closes #1522", fork=False):
    """A `pull_request_target` payload as GitHub sends it: `merged`, `head.ref`, `head.sha`."""
    own = {"full_name": REPOSITORY}
    return {"action": action, "pull_request": {
        "number": number, "merged": merged, "state": "closed", "body": body,
        "head": {"ref": head, "sha": sha, "repo": {"full_name": "fork/repo"} if fork else own},
        "base": {"ref": base, "repo": own}}}


class CiCleanupEventTest(unittest.TestCase):
    """The event filter of the cleanup workflow (#1494 AC3): only a sprint PR merged into
    `dev` or `proto/*`, with `remote_cleanup: ci`, cleans; every other event deletes nothing
    and says why."""

    TICKET = "feat/ticket-88.1-ci-branch-cleanup"

    @classmethod
    def setUpClass(cls):
        cls.cleaner = load_cleaner()

    def test_a_merged_sprint_pr_into_dev_or_proto_cleans_its_sprint(self):
        for base in ("dev", "proto/demo"):
            with self.subTest(base=base):
                action, sprint_pr, why = self.cleaner.ci_cleanup_event(
                    "pull_request_target", pr_event(base=base), "ci")

                self.assertEqual(action, "sprint", why)
                # The payload is read into gh's field names, which the library takes.
                self.assertEqual(sprint_pr, {"number": 100, "headRefName": SPRINT_HEAD,
                                             "headRefOid": "5" * 40, "baseRefName": base,
                                             "state": "MERGED", "body": "Closes #1522"})
                self.assertIn("#100", why)

    def test_every_other_event_cleans_nothing_and_says_why(self):
        cases = {
            "ticket PR into its sprint": ("pull_request_target",
                                          pr_event(head=self.TICKET, base=SPRINT_HEAD),
                                          "not a sprint branch"),
            "release PR": ("pull_request_target", pr_event(head="dev", base="main"),
                           "not a sprint branch"),
            "version bump": ("pull_request_target",
                             pr_event(head="chore/release-1.2.3", base="dev"),
                             "not a sprint branch"),
            "hotfix": ("pull_request_target", pr_event(head="hotfix/1.2.1-fix", base="main"),
                       "not a sprint branch"),
            "closed unmerged": ("pull_request_target", pr_event(merged=False),
                                "without merging"),
            "sprint PR into main": ("pull_request_target", pr_event(base="main"),
                                    "not dev or proto/*"),
            "sprint PR into a sprint": ("pull_request_target",
                                        pr_event(base="feat/sprint-89-next"),
                                        "not dev or proto/*"),
            "reopened": ("pull_request_target", pr_event(action="reopened"), "not a close"),
            "fork": ("pull_request_target", pr_event(fork=True), "fork"),
            "push": ("push", {}, "cleans nothing"),
        }
        for name, (event, payload, words) in cases.items():
            with self.subTest(case=name):
                action, value, why = self.cleaner.ci_cleanup_event(event, payload, "ci")

                self.assertEqual((action, value), ("skip", None), why)
                self.assertIn(words, why)

    def test_a_remote_cleanup_other_than_ci_deletes_nothing(self):
        events = (("pull_request_target", pr_event()), ("schedule", {}),
                  ("workflow_dispatch", {"inputs": {"delete": True}}))
        for value in ("per_pr", "sprint_batch", None, "CI"):
            for event, payload in events:
                with self.subTest(value=value, event=event):
                    action, detail, why = self.cleaner.ci_cleanup_event(event, payload, value)

                    self.assertEqual((action, detail), ("skip", None), why)
                    self.assertIn("remote_cleanup", why)
                    self.assertIn(repr(value), why)

    def test_a_skipped_event_reads_nothing_deletes_nothing_and_logs_why(self):
        reads = FakeReads([], {SPRINT_HEAD: "5" * 40})
        push, lines = FakePush(reads), []

        status = self.cleaner.ci_cleanup("pull_request_target", pr_event(merged=False), "ci",
                                         reads, out=lines.append, push=push)

        self.assertEqual((status, reads.calls, push.pushes), (0, [], []))
        self.assertEqual(len(lines), 1, lines)
        self.assertIn("without merging", lines[0])


class SweepReads(FakeReads):
    """The reads of a sweep over every PR of a fake repository: origin's heads, the PRs of a
    head, the merged PRs into a base, and the open PRs."""

    def __init__(self, pulls, tips, **kwargs):
        super().__init__([], tips, **kwargs)
        self.pulls = list(pulls)

    def origin_heads(self):
        self.calls.append(("origin_heads",))
        return sorted(self.tips.items())

    def head_pulls(self, branch):
        self.calls.append(("head_pulls", branch))
        return [pull for pull in self.pulls if pull["headRefName"] == branch]

    def merged_into(self, base):
        self.calls.append(("merged_into", base))
        return [pull for pull in self.pulls
                if pull["baseRefName"] == base and pull["state"] == "MERGED"]

    def open_pulls(self):
        self.calls.append(("open_pulls",))
        return [pull for pull in self.pulls if pull["state"] == "OPEN"]


class CiSweepTest(unittest.TestCase):
    """The sweep of the cleanup workflow (#1494 AC4): every merged ticket, changelog and sprint
    branch of a closed sprint still on origin, under the cleanup's proof; it deletes only when
    a dispatch says `delete: true`, and the weekly schedule only lists."""

    S87, S86, S88 = "feat/sprint-87-old", "feat/sprint-86-older", "feat/sprint-88-open"
    T87, C87, T86, T88 = ("feat/ticket-87.1-a", "docs/sprint-87-changelog",
                          "fix/ticket-86.2-b", "feat/ticket-88.1-c")
    TIPS = {S87: "a" * 40, T87: "b" * 40, C87: "c" * 40, T86: "d" * 40, S88: "e" * 40,
            T88: "f" * 40, "dev": "0" * 40, "main": "9" * 40, "feature/x": "8" * 40}

    @classmethod
    def setUpClass(cls):
        cls.cleaner = load_cleaner()

    def reads(self):
        tips = self.TIPS
        pulls = [merged_pull(90, self.S87, tips[self.S87], base="dev"),
                 merged_pull(91, self.T87, tips[self.T87], base=self.S87),
                 merged_pull(92, self.C87, tips[self.C87], base=self.S87),
                 # Sprint 86's branch is gone; its ticket head is left.
                 merged_pull(80, self.S86, "7" * 40, base="dev"),
                 merged_pull(81, self.T86, tips[self.T86], base=self.S86),
                 # Sprint 88 is still open: its merged ticket head stays.
                 merged_pull(95, self.T88, tips[self.T88], base=self.S88)]
        return SweepReads(pulls, dict(tips))

    def listed(self, lines):
        """The branches the records list to delete, from `- \\`<branch>\\`: \\`git push` lines."""
        return sorted(line.split("`")[1] for text in lines for line in text.splitlines()
                      if line.startswith("- `") and "`: `git push" in line)

    SWEPT = sorted([S87, T87, C87, T86])

    def test_the_sweep_finds_the_merged_sprint_pr_of_each_closed_sprint_left_on_origin(self):
        sprint_prs, notes = self.cleaner.sweep_sprint_prs(self.reads())

        self.assertEqual([pull["number"] for pull in sprint_prs], [80, 90])
        self.assertEqual([pull["headRefName"] for pull in sprint_prs], [self.S86, self.S87])
        self.assertEqual(len(notes), 1, notes)
        self.assertIn(self.S88, notes[0])
        self.assertIn("still open", notes[0])

    def test_a_dispatch_without_delete_and_the_schedule_list_and_delete_nothing(self):
        for event, payload in (("workflow_dispatch", {"inputs": {"delete": False}}),
                               ("workflow_dispatch", {"inputs": {"delete": "false"}}),
                               ("workflow_dispatch", {}), ("schedule", {})):
            with self.subTest(event=event, payload=payload):
                reads, lines = self.reads(), []
                push = FakePush(reads)

                status = self.cleaner.ci_cleanup(event, payload, "ci", reads,
                                                 out=lines.append, push=push)

                self.assertEqual((status, push.pushes), (0, []))
                self.assertEqual(self.listed(lines), self.SWEPT)
                self.assertIn("deletes nothing", lines[0])

    def test_a_dispatch_with_delete_deletes_exactly_the_listed_refs_each_leased(self):
        reads, lines = self.reads(), []
        self.cleaner.ci_cleanup("workflow_dispatch", {}, "ci", reads, out=lines.append,
                                push=FakePush(reads))
        listed = self.listed(lines)
        reads = self.reads()
        push = FakePush(reads)

        status = self.cleaner.ci_cleanup("workflow_dispatch", {"inputs": {"delete": True}},
                                         "ci", reads, out=[].append, push=push)

        self.assertEqual(status, 0)
        self.assertEqual(sorted(push.pushes), sorted((branch, self.TIPS[branch])
                                                     for branch in listed))
        for branch in (self.S88, self.T88, "dev", "main", "feature/x"):
            with self.subTest(branch=branch):
                self.assertIn(branch, reads.tips)

    def test_a_sweep_with_nothing_left_says_so(self):
        reads, lines = SweepReads([], {"dev": "0" * 40}), []

        status = self.cleaner.ci_cleanup("schedule", {}, "ci", reads, out=lines.append)

        self.assertEqual(status, 0)
        self.assertIn("No closed sprint has a branch left on origin", lines[-1])


class FakeIssues:
    """The sprint issues and their comments, without network."""

    def __init__(self, bodies, unreadable=None):
        self.bodies, self.comments, self.calls = dict(bodies), [], []
        # number -> the error its read raises (a PR number, a missing issue).
        self.unreadable = dict(unreadable or {})

    def issue_body(self, number):
        self.calls.append(("issue_body", number))
        if number in self.unreadable:
            raise self.unreadable[number]
        return self.bodies.get(number, "")

    def find_comment(self, number, marker):
        self.calls.append(("find_comment", number))
        return next(((comment["id"], comment["body"]) for comment in self.comments
                     if comment["issue"] == number and comment["body"].startswith(marker)),
                    None)

    def create_comment(self, number, body):
        self.calls.append(("create_comment", number))
        self.comments.append({"id": 700 + len(self.comments), "issue": number, "body": body})

    def edit_comment(self, comment_id, body):
        self.calls.append(("edit_comment", comment_id))
        next(comment for comment in self.comments if comment["id"] == comment_id)["body"] = body


class CiRecordTest(unittest.TestCase):
    """The record of the cleanup workflow (#1494 AC5): a run that deletes writes its record to
    the job summary and to one comment on the sprint issue, found again by its marker line; a
    rerun that finds every ref gone posts nothing."""

    TICKET, LETTERED = SprintCleanupTest.TICKET, SprintCleanupTest.LETTERED
    SHAS = SprintCleanupTest.SHAS
    SPRINT_ISSUE = f"Sprint 88\n\n**Sprint branch**: `{SPRINT_HEAD}`\n"

    @classmethod
    def setUpClass(cls):
        cls.cleaner = load_cleaner()

    def reads(self):
        return FakeReads([merged_pull(1, self.TICKET, self.SHAS[self.TICKET]),
                          merged_pull(2, self.LETTERED, self.SHAS[self.LETTERED])],
                         {branch: self.SHAS[branch]
                          for branch in (self.TICKET, self.LETTERED, SPRINT_HEAD)})

    def run_ci(self, reads, issues, push=None, event="pull_request_target", payload=None):
        lines, summary = [], []
        status = self.cleaner.ci_cleanup(event, payload or pr_event(), "ci", reads,
                                         out=lines.append, push=push or FakePush(reads),
                                         issues=issues, summary=summary.append,
                                         repository=REPOSITORY)
        return status, lines, summary

    def test_a_deleting_run_posts_its_record_as_one_comment_on_the_sprint_issue(self):
        reads, issues = self.reads(), FakeIssues({1522: self.SPRINT_ISSUE})

        status, _, summary = self.run_ci(reads, issues)

        self.assertEqual(status, 0)
        self.assertEqual(len(issues.comments), 1, issues.comments)
        comment = issues.comments[0]
        self.assertEqual(comment["issue"], 1522)
        self.assertEqual(summary, [comment["body"]])
        self.assertTrue(comment["body"].startswith(
            self.cleaner.CLEANUP_MARKER.format(branch=SPRINT_HEAD)))
        for branch in (self.TICKET, self.LETTERED, SPRINT_HEAD):
            with self.subTest(branch=branch):
                self.assertIn(self.cleaner.restore_command(branch, self.SHAS[branch]),
                              comment["body"])

    def test_a_rerun_posts_no_second_comment_and_changes_none(self):
        reads, issues = self.reads(), FakeIssues({1522: self.SPRINT_ISSUE})
        self.run_ci(reads, issues)
        first, calls = [dict(comment) for comment in issues.comments], len(issues.calls)

        status, _, summary = self.run_ci(reads, issues)

        self.assertEqual(status, 0)
        self.assertEqual(issues.comments, first)
        self.assertEqual(len(summary), 1)
        self.assertEqual(issues.calls[calls:], [])

    def test_a_later_run_that_deletes_more_adds_to_the_same_comment(self):
        reads, issues = self.reads(), FakeIssues({1522: self.SPRINT_ISSUE})
        refused = " ! [remote rejected] (refusing: ruleset)"
        self.run_ci(reads, issues, push=FakePush(reads, refuse={self.TICKET: refused}))

        status, _, _ = self.run_ci(reads, issues)

        self.assertEqual(status, 0)
        self.assertEqual(len(issues.comments), 1, issues.comments)
        body = issues.comments[0]["body"]
        self.assertEqual(body.count(self.cleaner.CLEANUP_MARKER.format(branch=SPRINT_HEAD)), 1)
        self.assertIn("refusing: ruleset", body)
        for branch in (self.LETTERED, self.TICKET):
            with self.subTest(branch=branch):
                self.assertIn(self.cleaner.restore_command(branch, self.SHAS[branch]), body)

    def test_the_sprint_issue_is_the_closed_issue_that_names_the_sprint_branch(self):
        reads = self.reads()
        issues = FakeIssues({5: "**Ticket branch**: `feat/ticket-88.1-x`\n",
                             1522: self.SPRINT_ISSUE})

        self.run_ci(reads, issues, payload=pr_event(body="Closes #5\n\nCloses #1522"))

        self.assertEqual([comment["issue"] for comment in issues.comments], [1522])

    def test_without_a_sprint_issue_the_record_stays_in_the_summary_with_a_warning(self):
        reads, issues = self.reads(), FakeIssues({1522: self.SPRINT_ISSUE})

        status, lines, summary = self.run_ci(reads, issues, payload=pr_event(body="Refs #1522"))

        self.assertEqual((status, issues.comments, len(summary)), (0, [], 1))
        warnings = [line for line in lines if line.startswith("::warning::")]
        self.assertEqual(len(warnings), 1, lines)
        self.assertIn("#100", warnings[0])

    def test_a_closed_number_that_cannot_be_read_is_skipped_with_a_warning(self):
        # A sprint PR body may close a PR number or a missing issue: the record still goes on
        # the sprint issue, and the run goes on to the next sprint.
        reads = self.reads()
        error = self.cleaner.CleanError("`gh issue view 7` failed (not an issue)")
        issues = FakeIssues({1522: self.SPRINT_ISSUE}, unreadable={7: error})

        status, lines, summary = self.run_ci(reads, issues,
                                             payload=pr_event(body="Closes #7\n\nCloses #1522"))

        self.assertEqual((status, len(summary)), (0, 1))
        self.assertEqual([comment["issue"] for comment in issues.comments], [1522])
        warnings = [line for line in lines if line.startswith("::warning::")]
        self.assertEqual(len(warnings), 1, lines)
        self.assertIn("#7", warnings[0])
        self.assertIn("not an issue", warnings[0])

    def test_with_no_readable_sprint_issue_the_record_stays_in_the_summary(self):
        reads = self.reads()
        error = self.cleaner.CleanError("`gh issue view 1522` failed (HTTP 404)")
        issues = FakeIssues({}, unreadable={1522: error})

        status, lines, summary = self.run_ci(reads, issues)

        self.assertEqual((status, issues.comments, len(summary)), (0, [], 1))
        warnings = [line for line in lines if line.startswith("::warning::")]
        self.assertEqual(len(warnings), 2, lines)
        self.assertIn("HTTP 404", warnings[0])
        self.assertIn("the job summary only", warnings[1])

    def test_a_run_that_deletes_nothing_posts_nothing(self):
        plain, issues = self.reads(), FakeIssues({1522: self.SPRINT_ISSUE})
        sprint_pr = dict(merged_pull(100, SPRINT_HEAD, self.SHAS[SPRINT_HEAD], base="dev"),
                         body="Closes #1522")
        reads = SweepReads([sprint_pr] + plain.merged, plain.tips)

        status, _, summary = self.run_ci(reads, issues, event="workflow_dispatch",
                                         payload={"inputs": {"delete": False}})

        self.assertEqual((status, issues.comments, len(summary)), (0, [], 1))
        self.assertEqual([call for call in issues.calls if call[0] != "issue_body"], [])


class GitHubIssuesTest(unittest.TestCase):
    """The live issue reads and writes of the record (#1494 AC5), through `gh` with the
    workflow token; the comment text goes on stdin, never on a command line."""

    @classmethod
    def setUpClass(cls):
        cls.cleaner = load_cleaner()

    def issues(self, outputs):
        self.commands, self.inputs, outputs = [], [], list(outputs)

        def run(command, **kwargs):
            self.commands.append(command)
            self.inputs.append(kwargs.get("input"))
            returncode, stdout = outputs.pop(0)
            return subprocess.CompletedProcess(command, returncode, stdout, "HTTP 403")

        return self.cleaner.GitHubIssues(run=run)

    def test_a_comment_is_found_by_its_marker_and_read_back(self):
        marker = self.cleaner.CLEANUP_MARKER.format(branch=SPRINT_HEAD)
        issues = self.issues([(0, "41\n42\n"), (0, f"{marker}\nold\n")])

        self.assertEqual(issues.find_comment(1522, marker), (41, f"{marker}\nold\n"))
        self.assertEqual(self.commands[0][:4], ["gh", "api", "--paginate",
                                                "repos/{owner}/{repo}/issues/1522/comments"])
        self.assertIn(json.dumps(marker), self.commands[0][-1])
        self.assertEqual(self.commands[1], ["gh", "api", "repos/{owner}/{repo}/issues/comments/41",
                                            "--jq", ".body"])

    def test_only_a_comment_the_workflow_wrote_counts_as_the_record(self):
        # A copied marker in another author's comment is never edited with the workflow token.
        marker = self.cleaner.CLEANUP_MARKER.format(branch=SPRINT_HEAD)
        issues = self.issues([(0, "")])

        self.assertIsNone(issues.find_comment(1522, marker))
        self.assertEqual(self.commands[0][-1],
                         '.[] | select(.user.login == "github-actions[bot]" and '
                         f'(.body | startswith({json.dumps(marker)}))) | .id')

    def test_a_comment_is_posted_and_edited_with_its_text_on_stdin(self):
        issues = self.issues([(0, "{}"), (0, "{}")])

        issues.create_comment(1522, "the record")
        issues.edit_comment(41, "the record, again")

        self.assertEqual(self.commands, [
            ["gh", "api", "--method", "POST", "repos/{owner}/{repo}/issues/1522/comments",
             "--input", "-"],
            ["gh", "api", "--method", "PATCH", "repos/{owner}/{repo}/issues/comments/41",
             "--input", "-"]])
        self.assertEqual([json.loads(text) for text in self.inputs],
                         [{"body": "the record"}, {"body": "the record, again"}])

    def test_a_failed_write_raises(self):
        issues = self.issues([(1, "")])

        with self.assertRaisesRegex(self.cleaner.CleanError, "HTTP 403"):
            issues.create_comment(1522, "the record")

    def test_the_sweep_reads_each_sprint_prs_body(self):
        commands = []

        def run(command, **kwargs):
            commands.append(command)
            return subprocess.CompletedProcess(command, 0, "[]", "")

        self.cleaner.GitHubReads(run=run).head_pulls(SPRINT_HEAD)

        self.assertIn("body", commands[0][-1].split(","))


def ci_environment(tmp, remote_cleanup, event_name, payload):
    """A checkout with `.agents/config.json` and the environment GitHub gives the job."""
    root = Path(tmp)
    (root / ".agents").mkdir()
    (root / ".agents" / "config.json").write_text(json.dumps({"remote_cleanup": remote_cleanup}))
    (root / "event.json").write_text(json.dumps(payload))
    (root / "summary.md").write_text("")
    return root, {"GITHUB_EVENT_NAME": event_name, "GITHUB_EVENT_PATH": str(root / "event.json"),
                  "GITHUB_STEP_SUMMARY": str(root / "summary.md"),
                  "GITHUB_REPOSITORY": REPOSITORY, "GH_TOKEN": "t0ken"}


class CiFailureTest(unittest.TestCase):
    """A cleanup job that cannot delete a ref, or cannot read, fails visibly (#1494 AC6): it
    names each ref it could not delete with the leased command to run by hand, records what it
    did before failing, and swallows no error."""

    TICKET, LETTERED = SprintCleanupTest.TICKET, SprintCleanupTest.LETTERED
    SHAS = SprintCleanupTest.SHAS

    @classmethod
    def setUpClass(cls):
        cls.cleaner = load_cleaner()

    def reads(self):
        return CiRecordTest.reads(self)

    def run_ci(self, reads, push):
        lines, issues = [], FakeIssues({1522: CiRecordTest.SPRINT_ISSUE})
        status = self.cleaner.ci_cleanup("pull_request_target", pr_event(), "ci", reads,
                                         out=lines.append, push=push, issues=issues,
                                         summary=[].append, repository=REPOSITORY)
        return status, lines, issues

    def test_a_failed_delete_fails_the_job_naming_the_ref_and_the_hand_command(self):
        reads = self.reads()
        refused = " ! [remote rejected] (refusing: ruleset)"

        status, lines, issues = self.run_ci(reads, FakePush(reads, refuse={self.TICKET: refused}))

        self.assertEqual(status, 1)
        errors = [line for line in lines if line.startswith("::error::")]
        self.assertEqual(len(errors), 1, lines)
        self.assertIn(self.TICKET, errors[0])
        self.assertIn("refusing: ruleset", errors[0])
        self.assertIn(" ".join(self.cleaner.leased_delete(self.TICKET, self.SHAS[self.TICKET])),
                      errors[0])
        self.assertIn("Not deleted", issues.comments[0]["body"])

    def test_a_push_that_cannot_run_is_recorded_and_the_other_refs_still_go(self):
        reads = self.reads()
        push = FakePush(reads)

        def broken(branch, tip):
            if branch == self.TICKET:
                raise FileNotFoundError(2, "No such file or directory", "git")
            return push(branch, tip)

        status, lines, issues = self.run_ci(reads, broken)

        self.assertEqual(status, 1)
        self.assertEqual(sorted(branch for branch, _ in push.pushes),
                         sorted([self.LETTERED, SPRINT_HEAD]))
        body = issues.comments[0]["body"]
        self.assertIn("could not run", body)
        self.assertIn(self.cleaner.restore_command(self.LETTERED, self.SHAS[self.LETTERED]), body)
        self.assertTrue(any(line.startswith("::error::") and self.TICKET in line
                            for line in lines), lines)

    def test_a_failed_read_fails_the_job_with_its_reason(self):
        reads = self.reads()

        def merged_into(base):
            raise self.cleaner.CleanError("`gh pr list` failed (HTTP 502)")

        reads.merged_into = merged_into
        lines = []
        with tempfile.TemporaryDirectory() as tmp:
            root, environ = ci_environment(tmp, "ci", "pull_request_target", pr_event())

            status = self.cleaner.ci_main(environ, root, reads=reads,
                                          issues=FakeIssues({}), out=lines.append)

        self.assertEqual(status, 1)
        self.assertTrue(any(line.startswith("::error::") and "HTTP 502" in line
                            for line in lines), lines)

    def test_an_unreadable_event_fails_the_job(self):
        lines = []
        with tempfile.TemporaryDirectory() as tmp:
            root, environ = ci_environment(tmp, "ci", "pull_request_target", {})
            (root / "event.json").write_text("not json")

            status = self.cleaner.ci_main(environ, root, reads=FakeReads([], {}),
                                          issues=FakeIssues({}), out=lines.append)

        self.assertEqual(status, 1)
        self.assertTrue(any(line.startswith("::error::") for line in lines), lines)


class CiSprintMergeTest(unittest.TestCase):
    """The merge of a sprint PR cleans its sprint with the workflow token (#1494 AC1): every
    merged head of the sprint and the sprint branch at the event's head SHA, each with one
    leased delete; open PRs are read again just before the deletes."""

    TICKET, LETTERED = SprintCleanupTest.TICKET, SprintCleanupTest.LETTERED
    SHAS = SprintCleanupTest.SHAS

    @classmethod
    def setUpClass(cls):
        cls.cleaner = load_cleaner()

    def reads(self):
        return CiRecordTest.reads(self)

    def test_the_merged_event_pr_cleans_its_sprint_leased_on_the_event_head(self):
        reads = self.reads()
        push = FakePush(reads)

        status = self.cleaner.ci_cleanup("pull_request_target", pr_event(), "ci", reads,
                                         out=[].append, push=push)

        self.assertEqual(status, 0)
        self.assertIn(("merged_into", SPRINT_HEAD), reads.calls)
        self.assertEqual(sorted(push.pushes), sorted((branch, self.SHAS[branch]) for branch in
                                                     (self.TICKET, self.LETTERED, SPRINT_HEAD)))

    def test_a_sprint_branch_moved_after_the_merge_is_kept(self):
        reads = self.reads()
        reads.tips[SPRINT_HEAD] = "6" * 40
        push, lines = FakePush(reads), []

        self.cleaner.ci_cleanup("pull_request_target", pr_event(), "ci", reads,
                                out=lines.append, push=push)

        self.assertNotIn(SPRINT_HEAD, [branch for branch, _ in push.pushes])
        self.assertIn(f"- `{SPRINT_HEAD}` at `666666666666`: its tip", "\n".join(lines))

    def test_open_prs_are_read_again_just_before_the_deletes(self):
        reads = self.reads()
        late = {"number": 9, "headRefName": self.TICKET, "baseRefName": "dev", "state": "OPEN"}
        answers = [[], [late]]
        reads.open_pulls = lambda: answers.pop(0) if len(answers) > 1 else answers[0]
        push, lines = FakePush(reads), []

        self.cleaner.ci_cleanup("pull_request_target", pr_event(), "ci", reads,
                                out=lines.append, push=push)

        self.assertNotIn(self.TICKET, [branch for branch, _ in push.pushes])
        self.assertIn(f"- `{self.TICKET}` at `111111111111`: open PR #9 (head) uses it",
                      "\n".join(lines))
        self.assertEqual(sorted(branch for branch, _ in push.pushes),
                         sorted([self.LETTERED, SPRINT_HEAD]))

    def test_git_reads_the_workflow_token_through_a_credential_helper(self):
        git_env = self.cleaner.ci_git_env({"GH_TOKEN": "t0ken"})

        self.assertEqual(git_env["GIT_CONFIG_COUNT"], "2")
        self.assertEqual((git_env["GIT_CONFIG_KEY_0"], git_env["GIT_CONFIG_VALUE_0"]),
                         ("credential.helper", ""))
        self.assertEqual(git_env["GIT_CONFIG_KEY_1"], "credential.helper")
        self.assertIn("$GH_TOKEN", git_env["GIT_CONFIG_VALUE_1"])
        self.assertNotIn("t0ken", "".join(git_env.values()))
        self.assertEqual(self.cleaner.ci_git_env({}), {})


class CiEntryTest(unittest.TestCase):
    """The `--ci` entry reads `remote_cleanup` from the checkout's config (#1494 AC11): only
    `ci` acts, and its records reach the job summary file."""

    @classmethod
    def setUpClass(cls):
        cls.cleaner = load_cleaner()

    def run_entry(self, remote_cleanup):
        reads = CiRecordTest.reads(CiRecordTest)
        push, lines = FakePush(reads), []
        issues = FakeIssues({1522: CiRecordTest.SPRINT_ISSUE})
        with tempfile.TemporaryDirectory() as tmp:
            root, environ = ci_environment(tmp, remote_cleanup, "pull_request_target",
                                           pr_event())
            status = self.cleaner.ci_main(environ, root, reads=reads, issues=issues, push=push,
                                          out=lines.append)
            summary = (root / "summary.md").read_text()
        return status, lines, push, summary, reads

    def test_a_project_without_remote_cleanup_ci_deletes_nothing(self):
        for value in ("per_pr", "sprint_batch"):
            with self.subTest(value=value):
                status, lines, push, summary, reads = self.run_entry(value)

                self.assertEqual((status, push.pushes, reads.calls, summary), (0, [], [], ""))
                self.assertIn("remote_cleanup", lines[0])

    def test_a_project_with_remote_cleanup_ci_cleans_and_writes_the_summary(self):
        status, _, push, summary, _ = self.run_entry("ci")

        self.assertEqual(status, 0)
        self.assertEqual(len(push.pushes), 3)
        self.assertTrue(summary.startswith(
            self.cleaner.CLEANUP_MARKER.format(branch=SPRINT_HEAD)))


MIGRATIONS = REPO_ROOT / "scripts" / "install_migrations.json"


class CleanerProtectedPathTest(unittest.TestCase):
    """agents_clean.py, which the sprint cleanup job runs with contents: write and which deletes
    remote branches, is a default protected path in new and updated projects (#1562)."""

    ENTRY = "scripts/agents_clean.py"

    def merge_helper(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("merge_helper_1562",
                                                      REPO_ROOT / "scripts" / "agent_merge.py")
        helper = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(helper)
        return helper

    def test_the_template_config_protects_the_cleaner(self):
        config = json.loads((REPO_ROOT / ".agents" / "config.json").read_text())
        self.assertIn(self.ENTRY, config["protected_paths"])

    def test_the_merge_helper_default_protects_the_cleaner_as_a_default_entry(self):
        helper = self.merge_helper()
        self.assertIn(self.ENTRY, helper.DEFAULT_PROTECTED_PATHS)
        # A default entry, not a required one (template ADR 0027): a project list is kept.
        self.assertNotIn(self.ENTRY, helper.REQUIRED_PROTECTED_PATHS)

    def test_the_previous_default_is_an_earlier_one(self):
        # template ADR 0028: the installer compares without the required entries, so a project
        # on the previous default (0.27.0 to 0.34.x) gains the cleaner on update. It is the
        # earlier default just before the first list that holds the cleaner, or the last
        # earlier one while only the current default holds it; a later release appends more
        # (0.38.0, #1862).
        helper = self.merge_helper()
        required = set(helper.REQUIRED_PROTECTED_PATHS)
        lists = [[entry for entry in each if entry not in required]
                 for each in (*helper.EARLIER_DEFAULT_PROTECTED_PATHS,
                              helper.DEFAULT_PROTECTED_PATHS)]
        first = next(index for index, each in enumerate(lists) if self.ENTRY in each)
        self.assertGreater(first, 0)
        self.assertEqual(lists[first - 1] + [self.ENTRY], lists[first])

    @unittest.skipUnless(MIGRATIONS.exists(),
                         "scripts/install_migrations.json is template-only: the installer does "
                         "not ship it into projects")
    def test_the_migrations_table_records_the_release_that_added_it(self):
        table = json.loads(MIGRATIONS.read_text())
        self.assertIn({"version": "0.35.0", "paths": [self.ENTRY]},
                      table["default_protected_paths"])


if __name__ == "__main__":
    unittest.main()
