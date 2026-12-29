"""Tests for scripts/review_base.py, which checks a PR against its base: template ADR 0026.

Each test builds a real temporary repository: a bare remote, the Reviewer's clone with the
ticket's head checked out, and a second clone that moves the sprint branch on the remote after
the first clone fetched it. Only `gh` is faked, on PATH, to answer
`gh pr view <n> --json baseRefName,headRefOid`. The temporary directory the helper adds its
worktree under is the test's own (TMPDIR, or `tempfile.tempdir` for a run in process).

Run: python3 -m unittest discover -s .agents/policy/tests -v
"""
import ast
import contextlib
import importlib.util
import io
import json
import os
import platform
import shutil
import shlex
import signal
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

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import policy  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "scripts" / "review_base.py"
SPRINT = "feat/sprint-1-demo"
TICKET = "feat/ticket-1.1-thing"
CONFLICT = "feat/ticket-1.2-clash"
OK_TEST = "test_sample.SampleTest.test_ok"
# Seconds the time-bound test lets the gate run, counted from the gate's start.
GATE_BOUND = 8
BAD_TEST = "test_sample.SampleTest.test_bad"
# A test directory name no distribution installs as a top-level package, unlike `tests`
# (bitsandbytes 0.42.0 ships one, #746): a test that needs an unshadowed namespace directory
# uses it, so the interpreter's site-packages cannot decide its result.
UNSHADOWED_DIR = "review_base_suite"
# A test directory under a dot directory has no dotted module name: it is named by path (#1133).
POLICY_TESTS_DIR = ".agents/policy/tests"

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

# A git that only logs: argument validation must fail before any git or gh call.
LOGGING_GIT = textwrap.dedent('''\
    import json, os, sys
    with open(os.environ["FAKE_GIT_LOG"], "a") as f:
        f.write(json.dumps(sys.argv[1:]) + "\\n")
    sys.exit(1)
''')

SAMPLE_TESTS = textwrap.dedent('''\
    import unittest


    class SampleTest(unittest.TestCase):
        def test_ok(self):
            self.assertTrue(True)

        def test_bad(self):
            self.assertEqual(1, 2)
''')


# A configuration without the key: `review_test_command` is absent, not null.
ABSENT = object()


def config_text(test_command, lint_command, review=ABSENT):
    # One key per line, with filler between, so the head and the base can each change one
    # command without a merge conflict. `review` is the review_test_command value (#1847).
    review_line = ("" if review is ABSENT
                   else f'  "review_test_command": {json.dumps(review)},\n')
    return (f'{{\n  "test_command": {json.dumps(test_command)},\n  "a": 1,\n  "b": 2,\n'
            f'  "c": 3,\n{review_line}  "lint_command": {json.dumps(lint_command)}\n}}\n')


def load_module():
    spec = importlib.util.spec_from_file_location("review_base_under_test", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


IMPORT_PROBE = textwrap.dedent('''\
    import importlib, importlib.util, os, sys
    print("child cwd:", os.getcwd(), "->", os.path.realpath(os.getcwd()))
    for entry in sys.path:
        print("sys.path:", entry or "(empty)", "->", os.path.realpath(entry or "."))
    parts = sys.argv[1].split(".")
    for end in range(1, len(parts) + 1):
        name = ".".join(parts[:end])
        try:
            spec = importlib.util.find_spec(name)
        except Exception as error:
            print(f"{name}: {type(error).__name__}: {error}")
            break
        if spec is None:
            print(f"{name}: not found")
            break
        print(f"{name}: {spec.origin}", list(spec.submodule_search_locations or []))
    module = ".".join(parts[:2])
    try:
        importlib.import_module(module)
        print(f"import {module}: ok")
    except Exception as error:
        print(f"import {module}: {type(error).__name__}: {error}")
''')


def import_report(env, root, test):
    """What a failed base run of `test` from `root` needs to tell its causes apart (#549): the
    platform, the temporary and checkout paths with their real paths, and where Python finds
    each package of the test id, run as review_base.py runs the tests (same interpreter,
    environment, and PYTHONPATH). review_base.py runs in a worktree under TMPDIR, so the report
    runs in a copy of `root` (without .git) made there. It returns error text, never raises."""
    scratch = None
    try:
        env = dict(env)
        tmpdir = env.get("TMPDIR")
        scratch = tempfile.mkdtemp(prefix="review-base-report-",
                                   dir=tmpdir if tmpdir and os.path.isdir(tmpdir) else None)
        copy = os.path.join(scratch, "base")
        shutil.copytree(root, copy, ignore=shutil.ignore_patterns(".git"))
        path = load_module().test_directories(copy, [test])
        env["PYTHONPATH"] = os.pathsep.join([*path, *filter(None, [env.get("PYTHONPATH")])])
        lines = [
            "", "--- import report (#549) ---",
            f"platform: {sys.platform} {platform.platform()}",
            f"python: {sys.version.split()[0]} {sys.executable}",
            f"TMPDIR: {tmpdir} -> {os.path.realpath(tmpdir or '.')}",
            f"tempfile.gettempdir(): {tempfile.gettempdir()} -> "
            f"{os.path.realpath(tempfile.gettempdir())}",
            f"root (copy of {root}): {copy} -> {os.path.realpath(copy)}",
            f"PYTHONPATH: {env['PYTHONPATH']}"]
        probe = subprocess.run([sys.executable, "-c", IMPORT_PROBE, test], cwd=copy, env=env,
                               capture_output=True, text=True, timeout=60, check=False)
        lines += [*probe.stdout.splitlines(), *probe.stderr.splitlines()]
        return "\n".join(lines) + "\n"
    except Exception as error:
        return f"\n--- import report (#549) failed: {type(error).__name__}: {error}\n"
    finally:
        if scratch:
            shutil.rmtree(scratch, ignore_errors=True)


def assert_helper_passed(case, result, env, root, test):
    """Fail with the helper's output; the import report is built only when it failed."""
    if result.returncode != 0:
        case.fail(result.stdout + result.stderr + import_report(env, root, test))


class ReviewBaseFixture(unittest.TestCase):
    def setUp(self):
        self.use(copy_of_fixture(self, self.build))
        for clone in (self.repo, self.other):
            self.git("remote", "set-url", "origin", str(self.remote), cwd=clone)
        self.head = self.git("rev-parse", TICKET)
        self.conflict_head = self.git("rev-parse", CONFLICT)
        self.set_pr(SPRINT, self.head)

    def use(self, tmp):
        self.tmp = tmp
        self.env = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1",
                        GIT_AUTHOR_NAME="Test", GIT_AUTHOR_EMAIL="test@example.com",
                        GIT_COMMITTER_NAME="Test", GIT_COMMITTER_EMAIL="test@example.com",
                        **QUIET_GIT)
        self.env["PATH"] = f"{self.tmp / 'bin'}{os.pathsep}{self.env['PATH']}"
        self.env["FAKE_GH_LOG"] = str(self.tmp / "gh.log")
        self.env["FAKE_GH_PR"] = str(self.tmp / "pr.json")
        self.env["TMPDIR"] = str(self.tmp / "t")
        self.remote = self.tmp / "remote.git"
        self.repo = self.tmp / "repo"
        self.other = self.tmp / "other"
        self.tmpdir = self.tmp / "t"

    def build(self, tmp):
        self.use(tmp)
        (self.tmp / "bin").mkdir()
        write_python_fake(self.tmp / "bin" / "gh", FAKE_GH)
        self.tmpdir.mkdir()

        bare_push_target(self.remote, env=self.env, branch="main")
        self.git("clone", str(self.remote), str(self.repo), cwd=self.tmp)
        self.commit(self.repo, {"README.md": "Readme\n"})
        self.git("push", "-u", "origin", "main")
        self.git("switch", "-c", SPRINT)
        self.commit(self.repo, {
            # This interpreter, never the python3 on PATH (#736).
            ".agents/config.json": config_text(
                f"{shlex.quote(sys.executable)} -m unittest {OK_TEST}", "{{LINT_COMMAND}}"),
            "test_sample.py": SAMPLE_TESTS, "app.py": "value = 1\n"})
        self.git("push", "-u", "origin", SPRINT)
        self.git("switch", "-c", CONFLICT)
        self.commit(self.repo, {"app.py": "value = 2\n"})
        self.git("push", "-u", "origin", CONFLICT)
        self.git("switch", "-c", TICKET, SPRINT)
        # The head's own config would fail the gate: the helper must read the base's.
        self.commit(self.repo, {".agents/config.json": config_text("false", "{{LINT_COMMAND}}"),
                                "notes.txt": "a note\n"})
        self.git("push", "-u", "origin", TICKET)
        # The base moves on the remote after the Reviewer's clone last fetched it.
        self.git("clone", "-b", SPRINT, str(self.remote), str(self.other), cwd=self.tmp)
        self.commit(self.other, {"app.py": "value = 3\n"})
        self.git("push", "origin", SPRINT, cwd=self.other)

    # --- helpers -------------------------------------------------------------------------

    def git(self, *args, cwd=None):
        result = subprocess.run(["git", *args], cwd=cwd or self.repo, env=self.env,
                                capture_output=True, text=True, check=False, timeout=60)
        if result.returncode != 0:
            raise AssertionError(f"git {' '.join(args)} failed: {result.stderr}")
        return result.stdout.strip()

    def commit(self, clone, files):
        for name, content in files.items():
            path = clone / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content)
            self.git("add", name, cwd=clone)
        self.git("commit", "-q", "--allow-empty", "-m", "change " + " ".join(files),
                 cwd=clone)
        return self.git("rev-parse", "HEAD", cwd=clone)

    def set_base_config(self, lint_command):
        """Push a new base commit whose config has this lint_command (the head keeps its own)."""
        config = self.other / ".agents" / "config.json"
        original = json.loads(config.read_text())
        self.commit(self.other, {".agents/config.json": config_text(
            original["test_command"], lint_command)})
        self.git("push", "origin", SPRINT, cwd=self.other)

    def head_on_review_command(self, review=ABSENT, head_review=ABSENT):
        """Push a base commit whose config sets review_test_command to `review` (ABSENT: no
        key), then check out a head on top of it whose own config sets `head_review`, as the
        Reviewer's checkout; return the head (#1847). The head contains the base, so the merge
        is clean."""
        config = json.loads((self.other / ".agents" / "config.json").read_text())
        self.commit(self.other, {".agents/config.json": config_text(
            config["test_command"], config["lint_command"], review)})
        self.git("push", "origin", SPRINT, cwd=self.other)
        self.git("fetch", "origin")
        self.git("switch", "-q", "-C", "review-command-head", f"origin/{SPRINT}")
        head = self.commit(self.repo, {".agents/config.json": config_text(
            "false", "{{LINT_COMMAND}}", head_review)})
        self.set_pr(SPRINT, head)
        return head

    def set_pr(self, base, head):
        (self.tmp / "pr.json").write_text(json.dumps({"baseRefName": base, "headRefOid": head}))

    def gh_calls(self):
        log = self.tmp / "gh.log"
        return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []

    def run_helper(self, *args, cwd=None):
        with mock.patch.object(tempfile, "tempdir", str(self.tmpdir)):
            return run_script(SCRIPT, args, env=self.env, cwd=cwd or self.repo, timeout=120)

    def run_in_process(self, module, *args):
        """module.main(args) from the clone, with the fixture's environment."""
        saved = os.getcwd()
        os.chdir(self.repo)
        self.addCleanup(os.chdir, saved)
        with mock.patch.dict(os.environ, self.env, clear=True), \
                mock.patch.object(tempfile, "tempdir", str(self.tmpdir)), \
                contextlib.redirect_stdout(io.StringIO()) as out, \
                contextlib.redirect_stderr(io.StringIO()) as err:
            status = module.main(list(args))
        self.output = out.getvalue() + err.getvalue()
        return status

    def worktrees(self):
        listing = self.git("worktree", "list", "--porcelain")
        return [line[len("worktree "):] for line in listing.splitlines()
                if line.startswith("worktree ")]

    def assert_cleaned_up(self):
        self.assertEqual(self.worktrees(), [str(self.repo)])
        self.assertEqual(sorted(p.name for p in self.tmpdir.iterdir()
                                if p.name.startswith("review-base-")), [])

    def refs(self):
        return dict(line.split(" ", 1)[::-1] for line in
                    self.git("for-each-ref", "--format=%(objectname) %(refname)").splitlines())


class ArgumentTest(unittest.TestCase):
    """Every malformed input exits 3 before any git or gh call (Decision 3)."""

    HEAD = "a" * 40

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.tmp)
        (self.tmp / "bin").mkdir()
        for name, text in (("gh", FAKE_GH), ("git", LOGGING_GIT)):
            write_python_fake(self.tmp / "bin" / name, text)
        (self.tmp / "pr.json").write_text("null")
        self.env = dict(os.environ, PATH=f"{self.tmp / 'bin'}{os.pathsep}{os.environ['PATH']}",
                        FAKE_GH_LOG=str(self.tmp / "gh.log"),
                        FAKE_GIT_LOG=str(self.tmp / "git.log"))

    def run_helper(self, *args):
        return run_script(SCRIPT, args, env=self.env, cwd=self.tmp)

    def called(self):
        return (self.tmp / "gh.log").exists() or (self.tmp / "git.log").exists()

    def test_malformed_input_exits_3_before_any_call(self):
        head = self.HEAD
        cases = [
            [], ["12"], ["--head", head], ["abc", "--head", head], ["-1", "--head", head],
            ["١٢", "--head", head], ["12", "13", "--head", head],
            ["12", "--head"], ["12", "--head", head.upper()], ["12", "--head", head[:39]],
            ["12", "--head", head + "a"], ["12", "--head", "g" * 40],
            ["12", "--head", head, "--head", head], ["12", f"--head={head}"],
            ["12", "--he", head], ["12", "--head", head, "--foo"],
            ["12", "--head", head, "--test"], ["12", "--head", head, "--test", "-x"],
            ["12", "--head", head, "--test", "a/b"], ["12", "--head", head, "--test", "a..b"],
            ["12", "--head", head, "--test", "1a"], ["12", "--head", head, "--test", "a."],
            ["12", "--head", head, "--test", "tests/test_x.py"],
            ["12", "--head", head, "--test", "été"],
            ["12", "--head", head, *sum((["--test", f"t.T.t{n}"] for n in range(11)), [])],
            ["12", "--head", head, "--gate", "coverage_command"],
            ["12", "--head", head, "--gate", "test_command", "--gate", "lint_command"],
            ["12", "--head", head, "--gate"],
            ["12", "--head", head, "--timeout", "29"], ["12", "--head", head, "--timeout", "571"],
            ["12", "--head", head, "--timeout", "60s"], ["12", "--head", head, "--timeout", "-5"],
            ["12", "--head", head, "--timeout", "60", "--timeout", "60"],
        ]
        for args in cases:
            with self.subTest(args=args):
                result = self.run_helper(*args)
                self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
                self.assertFalse(self.called(), "a git or gh call ran")
                self.assertIn("Error", result.stderr)

    def test_help_prints_the_usage_and_names_head_helpers(self):
        # AC2 of #1667: --help says how to run a head's new helpers with the base's code.
        for args in (["--help"], ["-h"], ["12", "--head", self.HEAD, "--help"]):
            with self.subTest(args=args):
                result = self.run_helper(*args)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertFalse(self.called(), "a git or gh call ran")
                self.assertIn("--head-helpers", result.stdout)
                self.assertIn("MISSING MODULE", result.stdout)
                self.assertEqual(result.stderr, "")

    def test_the_bound_takes_30_to_570_seconds(self):
        for timeout in ("30", "300", "570"):
            with self.subTest(timeout=timeout):
                result = self.run_helper("12", "--head", self.HEAD, "--timeout", timeout,
                                         "--test", OK_TEST, "--test", BAD_TEST)
                # Valid input reaches git (here a fake that fails: exit 3 after the call).
                self.assertEqual(result.returncode, 3)
                self.assertTrue(self.called())
                (self.tmp / "git.log").unlink(missing_ok=True)
                (self.tmp / "gh.log").unlink(missing_ok=True)

    def test_against_needs_head_tests_and_a_full_commit_id(self):
        # #1847 AC4: refused with exit 3 before any git or gh call, so no worktree is added.
        self.plant_test_files()
        head, other = self.HEAD, "b" * 40
        cases = [
            ["--test", POLICY_FILE, "--against", other],
            ["--test", OK_TEST, "--against", other],
            ["--against", other],
            ["--test", POLICY_FILE, "--head-tests", "--against"],
            ["--test", POLICY_FILE, "--head-tests", "--against", other[:39]],
            ["--test", POLICY_FILE, "--head-tests", "--against", other.upper()],
            ["--test", POLICY_FILE, "--head-tests", "--against", "HEAD~1"],
            ["--test", POLICY_FILE, "--head-tests", "--against", other, "--against", other],
        ]
        for args in cases:
            with self.subTest(args=args):
                result = self.run_helper("12", "--head", head, *args)
                self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
                self.assertFalse(self.called(), "a git or gh call ran")
                self.assertIn("--against", result.stderr)
                self.assertIn("usage: review_base.py", result.stderr)

    def test_against_with_head_tests_is_accepted(self):
        self.plant_test_files()
        result = self.run_helper("12", "--head", self.HEAD, "--test", POLICY_FILE,
                                 "--head-tests", "--against", "b" * 40)
        # Valid input reaches git (here a fake that fails: exit 3 after the call).
        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
        self.assertTrue(self.called())

    def test_help_names_the_review_test_command_its_default_and_against(self):
        # #1847 DoD: --help names the key, its default, and --against.
        result = self.run_helper("--help")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        for text in ("review_test_command", "{ids}", "python3 -m unittest <ids>", "--against"):
            with self.subTest(text=text):
                self.assertIn(text, result.stdout)

    def test_ten_tests_and_a_gate_are_accepted(self):
        tests = sum((["--test", f"pkg.mod.T.test_{n}"] for n in range(10)), [])
        result = self.run_helper("12", "--head", self.HEAD, *tests, "--gate", "lint_command")
        self.assertEqual(result.returncode, 3)
        self.assertTrue(self.called())

    def plant_test_files(self):
        """A policy test file in the checkout (the working directory), a second file of the
        same module name, and symlinks that lead out of the checkout (#1133)."""
        (self.tmp / POLICY_TESTS_DIR).mkdir(parents=True)
        (self.tmp / POLICY_TESTS_DIR / "test_mod.py").write_text(SAMPLE_TESTS)
        (self.tmp / "other").mkdir()
        (self.tmp / "other" / "test_mod.py").write_text(SAMPLE_TESTS)
        outside = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, outside)
        (outside / "test_far.py").write_text(SAMPLE_TESTS)
        (self.tmp / "test_link.py").symlink_to(outside / "test_far.py")
        (self.tmp / "linkdir").symlink_to(outside)
        return outside

    def test_a_test_path_outside_the_checkout_is_a_usage_error(self):
        outside = self.plant_test_files()
        head = self.HEAD
        cases = [
            [str(self.tmp / POLICY_FILE)], [str(outside / "test_far.py")],
            [f"../{self.tmp.name}/{POLICY_FILE}"],
            [".agents/policy/../policy/tests/test_mod.py"],
            [f"./{POLICY_FILE}"], [f"{POLICY_TESTS_DIR}//test_mod.py"],
            ["test_link.py:SampleTest"], ["linkdir/test_far.py"], ["linkdir/test_far.py:SampleTest"],
            [f"{POLICY_TESTS_DIR}/test_missing.py"], [POLICY_TESTS_DIR],
            [f"{POLICY_TESTS_DIR}/test-mod.py"], [f"{POLICY_FILE}:"], [f"{POLICY_FILE}:1a"],
            [f"{POLICY_FILE}:A..b"], [f"{POLICY_FILE}::A"], [f"{POLICY_FILE}:A:b"],
            [POLICY_FILE, "other/test_mod.py"],
        ]
        for paths in cases:
            with self.subTest(paths=paths):
                tests = sum((["--test", path] for path in paths), [])
                result = self.run_helper("12", "--head", head, *tests)
                self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
                self.assertFalse(self.called(), "a git or gh call ran")
                self.assertIn("Error", result.stderr)
                self.assertIn("usage: review_base.py", result.stderr)

    def test_head_tests_takes_only_test_paths(self):
        self.plant_test_files()
        for args in (["--head-tests"], ["--test", OK_TEST, "--head-tests"],
                     ["--test", POLICY_FILE, "--head-tests", "--head-tests"],
                     ["--test", POLICY_FILE, "--head-helpers"],
                     ["--test", POLICY_FILE, "--head-tests", "--head-helpers", "--head-helpers"]):
            with self.subTest(args=args):
                result = self.run_helper("12", "--head", self.HEAD, *args)
                self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
                self.assertFalse(self.called(), "a git or gh call ran")
                self.assertIn("usage: review_base.py", result.stderr)

    def test_a_test_path_inside_the_checkout_is_accepted(self):
        self.plant_test_files()
        for args in (["--test", POLICY_FILE], ["--test", f"{POLICY_FILE}:SampleTest.test_ok"],
                     ["--test", f"{POLICY_FILE}:SampleTest", "--test", OK_TEST],
                     ["--test", f"{POLICY_FILE}:SampleTest.test_ok", "--head-tests"],
                     ["--test", POLICY_FILE, "--head-tests", "--head-helpers"]):
            with self.subTest(args=args):
                result = self.run_helper("12", "--head", self.HEAD, *args)
                # Valid input reaches git (here a fake that fails: exit 3 after the call).
                self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
                self.assertTrue(self.called())
                (self.tmp / "git.log").unlink(missing_ok=True)
                (self.tmp / "gh.log").unlink(missing_ok=True)


class StandaloneTest(unittest.TestCase):
    """The Reviewer runs one copied file (Decision 1): the standard library only, nothing from
    scripts/."""

    def test_it_imports_only_the_standard_library(self):
        tree = ast.parse(SCRIPT.read_text())
        names = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                self.assertEqual(node.level, 0, "relative import")
                names.add(node.module.split(".")[0])
        self.assertTrue(names)
        self.assertLessEqual(names, set(sys.stdlib_module_names), names)
        self.assertNotIn("sys.path", SCRIPT.read_text())


class MergeTest(ReviewBaseFixture):
    def test_a_clean_merge_exits_0_and_fetches_the_moved_base(self):
        before = self.refs()
        result = self.run_helper("7", "--head", self.head)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        lines = result.stdout.splitlines()
        self.assertEqual(lines[0], "leftovers: none")
        self.assertIn("merge: clean", result.stdout)
        self.assertIn("head contains base: no", result.stdout)
        base = self.git("rev-parse", SPRINT, cwd=self.other)
        self.assertIn(base, result.stdout)
        # Only the remote-tracking ref of the base moved.
        after = self.refs()
        changed = {ref for ref in set(before) | set(after) if before.get(ref) != after.get(ref)}
        self.assertEqual(changed, {f"refs/remotes/origin/{SPRINT}"})
        self.assertEqual(after[f"refs/remotes/origin/{SPRINT}"], base)
        self.assertEqual(self.gh_calls(), [["pr", "view", "7", "--json",
                                            "baseRefName,headRefOid"]])
        self.assertEqual(self.git("status", "--porcelain"), "")
        self.assertFalse((self.repo / ".git" / "FETCH_HEAD").exists())
        self.assert_cleaned_up()

    def test_a_conflict_exits_1_naming_the_files(self):
        self.set_pr(SPRINT, self.conflict_head)
        result = self.run_helper("7", "--head", self.conflict_head)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("merge: conflict", result.stdout)
        self.assertIn("app.py", result.stdout)
        self.assertNotIn("merge: clean", result.stdout)

    def test_a_head_that_contains_the_base_says_so(self):
        self.git("fetch", "origin")
        self.git("switch", "-c", "up-to-date", f"origin/{SPRINT}")
        head = self.commit(self.repo, {"later.txt": "x\n"})
        self.set_pr(SPRINT, head)
        result = self.run_helper("7", "--head", head)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("head contains base: yes", result.stdout)

    def test_a_head_that_differs_from_gh_exits_3_naming_both(self):
        result = self.run_helper("7", "--head", self.conflict_head)
        self.assertEqual(result.returncode, 3)
        output = result.stdout + result.stderr
        self.assertIn(self.head, output)
        self.assertIn(self.conflict_head, output)
        self.assertNotIn("merge: clean", result.stdout)

    def test_a_head_missing_from_the_repository_exits_3_naming_both(self):
        missing = "0123456789abcdef0123456789abcdef01234567"
        self.set_pr(SPRINT, missing)
        result = self.run_helper("7", "--head", missing)
        self.assertEqual(result.returncode, 3)
        self.assertIn(missing, result.stdout + result.stderr)
        self.assertIn("missing", result.stdout + result.stderr)

    def test_malformed_gh_values_exit_3(self):
        cases = [{"baseRefName": "-x", "headRefOid": self.head},
                 {"baseRefName": "a..b", "headRefOid": self.head},
                 {"baseRefName": "@{-1}", "headRefOid": self.head},
                 {"baseRefName": "a b", "headRefOid": self.head},
                 {"baseRefName": 5, "headRefOid": self.head},
                 {"baseRefName": SPRINT, "headRefOid": self.head[:12]},
                 {"baseRefName": SPRINT, "headRefOid": self.head.upper()},
                 {"baseRefName": SPRINT},
                 [SPRINT, self.head],
                 None]
        for pr in cases:
            with self.subTest(pr=pr):
                (self.tmp / "pr.json").write_text(json.dumps(pr))
                before = self.refs()
                result = self.run_helper("7", "--head", self.head)
                self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
                self.assertIn("Error", result.stderr)
                self.assertEqual(self.refs(), before)

    def test_a_base_missing_on_the_remote_exits_3(self):
        self.set_pr("feat/sprint-9-gone", self.head)
        result = self.run_helper("7", "--head", self.head)
        self.assertEqual(result.returncode, 3)
        self.assertIn("feat/sprint-9-gone", result.stderr)


# Each test runs a nested test suite on the base: the slow tier (#1617).
@slow
class BaseRunTest(ReviewBaseFixture):
    def test_a_test_that_passes_on_the_base(self):
        result = self.run_helper("7", "--head", self.head, "--test", OK_TEST)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(f"tests on base: passed ({OK_TEST})", result.stdout)
        self.assert_cleaned_up()

    def test_a_test_that_fails_on_the_base_exits_1_naming_it(self):
        result = self.run_helper("7", "--head", self.head, "--test", OK_TEST, "--test", BAD_TEST)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("tests on base: FAILED", result.stdout)
        self.assertIn(BAD_TEST, result.stdout)
        self.assertNotIn("passed", result.stdout.split("tests on base:")[1].splitlines()[0])
        self.assert_cleaned_up()

    def test_without_the_key_the_tests_run_with_python_unittest(self):
        # #1847 AC1: a base without review_test_command runs `python3 -m unittest <ids>` and
        # prints what it printed before; the head's key is never read.
        head = self.head_on_review_command(head_review="false {ids}")

        result = self.run_helper("7", "--head", head, "--test", OK_TEST)

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(f"\ntests on base: passed ({OK_TEST})\n", result.stdout)
        self.assertNotIn("review_test_command", result.stdout + result.stderr)
        self.assert_cleaned_up()

    def configured(self, marker, tail=True):
        """A review_test_command that writes its working directory and each id it receives,
        one per line, to `marker`; then, with `tail`, runs them with this interpreter."""
        command = f"printf '%s\\n' \"$PWD\" {{ids}} > {shlex.quote(str(marker))}"
        if tail:
            command += f"; {shlex.quote(sys.executable)} -m unittest {{ids}}"
        return command

    def assert_ran_in_the_base_worktree(self, where):
        self.assertTrue(Path(where).name == "base"
                        and Path(where).parent.name.startswith("review-base-"), where)
        self.assertEqual(Path(where).parent.parent.resolve(), self.tmpdir.resolve())

    def test_the_base_review_test_command_runs_the_ids_in_the_base_worktree(self):
        # #1847 AC2: the base's template, never the head's, with each id substituted.
        marker = self.tmp / "ids.txt"
        head = self.head_on_review_command(review=self.configured(marker),
                                           head_review="false {ids}")

        result = self.run_helper("7", "--head", head, "--test", OK_TEST)

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(f"\ntests on base: passed ({OK_TEST})\n", result.stdout)
        self.assertIn("review_test_command", result.stdout)
        where, *ids = marker.read_text().splitlines()
        self.assert_ran_in_the_base_worktree(where)
        self.assertEqual(ids, [OK_TEST])
        self.assert_cleaned_up()

    def test_a_failing_review_test_command_names_each_id_it_received(self):
        marker = self.tmp / "ids.txt"
        head = self.head_on_review_command(review=self.configured(marker))

        result = self.run_helper("7", "--head", head, "--test", OK_TEST, "--test", BAD_TEST)

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(f"tests on base: FAILED, exit 1 ({OK_TEST} {BAD_TEST})", result.stdout)
        self.assertIn("AssertionError: 1 != 2", result.stdout)
        self.assertEqual(marker.read_text().splitlines()[1:], [OK_TEST, BAD_TEST])
        self.assert_cleaned_up()

    def test_head_tests_pass_each_test_path_as_given(self):
        marker = self.tmp / "ids.txt"
        head = self.head_on_review_command(review=self.configured(marker, tail=False))
        test = "test_sample.py:SampleTest.test_ok"

        result = self.run_helper("7", "--head", head, "--test", test, "--head-tests")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(f"tests on base: passed ({test})", result.stdout)
        self.assertEqual(marker.read_text().splitlines()[1:], [test])
        self.assert_cleaned_up()

    def test_a_review_test_command_that_is_no_template_exits_3(self):
        # #1847 AC2: not a string, or no `{ids}`: refused before a worktree is added.
        for value in (5, None, "", "make test", ["{ids}"], "{{REVIEW_TEST_COMMAND}}",
                      "make test IDS={id}"):
            with self.subTest(value=value):
                head = self.head_on_review_command(review=value)
                result = self.run_helper("7", "--head", head, "--test", OK_TEST)
                self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
                self.assertIn("review_test_command", result.stderr)
                self.assertIn("{ids}", result.stderr)
                self.assertNotIn("tests on base", result.stdout)
                self.assert_cleaned_up()

    def push_helper_tests(self, package=True, helper="VALUE = 1\n", directory="tests"):
        """Push to the base a `tests/` directory (or `directory`) whose test imports a helper
        beside it by bare name. With `package`, `tests/__init__.py` makes it a regular package,
        which no `tests` package elsewhere on sys.path (a site-packages that installed one,
        #549) can shadow; without, it is a PEP 420 namespace package, which any such package
        shadows."""
        files = {
            f"{directory}/helper_mod.py": helper,
            f"{directory}/test_uses_helper.py": textwrap.dedent('''\
                import unittest

                from helper_mod import VALUE


                class UsesHelperTest(unittest.TestCase):
                    def test_ok(self):
                        self.assertEqual(VALUE, 1)
            ''')}
        if package:
            files[f"{directory}/__init__.py"] = ""
        self.commit(self.other, files)
        self.git("push", "origin", SPRINT, cwd=self.other)
        return f"{directory}.test_uses_helper.UsesHelperTest.test_ok"

    def plant_shadowing_tests_package(self):
        """A regular `tests` package on PYTHONPATH, as miniforge's site-packages holds one on
        the maintainer's Mac (#549); return its `__init__.py`."""
        shadow = self.tmp / "site" / "tests"
        shadow.mkdir(parents=True)
        (shadow / "__init__.py").write_text("")
        self.env["PYTHONPATH"] = str(self.tmp / "site")
        return shadow / "__init__.py"

    def test_a_test_in_a_directory_finds_the_helpers_beside_it(self):
        # tests/test_*.py import their helpers by bare name (`install_support`, #525): the
        # directory of the named module is on the path, as `discover -s tests` puts it (#512).
        test = self.push_helper_tests()

        result = self.run_helper("7", "--head", self.head, "--test", test, "--test", OK_TEST)

        assert_helper_passed(self, result, self.env, self.other, test)
        self.assertIn(f"tests on base: passed ({test} {OK_TEST})", result.stdout)
        self.assert_cleaned_up()

    def test_the_helper_directory_test_ignores_a_tests_package_on_the_path(self):
        # #549: whatever the interpreter's site-packages holds, the test above passes.
        self.plant_shadowing_tests_package()
        test = self.push_helper_tests()

        result = self.run_helper("7", "--head", self.head, "--test", test)

        assert_helper_passed(self, result, self.env, self.other, test)
        self.assertNotIn("shadows", result.stdout)
        self.assert_cleaned_up()

    def test_a_shadowed_namespace_test_directory_is_named_on_failure(self):
        # A project whose tests/ has no __init__.py passes its own `discover -s tests` on such
        # an interpreter, but the dotted id cannot import: the failure names the cause.
        shadow = self.plant_shadowing_tests_package()
        test = self.push_helper_tests(package=False)

        result = self.run_helper("7", "--head", self.head, "--test", test)

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("tests on base: FAILED", result.stdout)
        self.assertIn(f"`tests` resolves to {shadow}, a regular package outside the base "
                      f"worktree, which shadows the namespace directory tests/", result.stdout)
        self.assertIn("__init__.py", result.stdout.split("shadows")[1])
        self.assertIn("--gate test_command", result.stdout.split("shadows")[1])
        self.assert_cleaned_up()

    def test_an_unshadowed_namespace_test_failure_names_no_package(self):
        # #746: a `tests` package in the interpreter's site-packages (planted here) must not
        # reach this test.
        self.plant_shadowing_tests_package()
        test = self.push_helper_tests(package=False, helper="VALUE = 2\n",
                                      directory=UNSHADOWED_DIR)

        result = self.run_helper("7", "--head", self.head, "--test", test)

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("tests on base: FAILED", result.stdout)
        self.assertNotIn("shadows", result.stdout)
        self.assert_cleaned_up()

    def test_a_failed_package_probe_is_named_and_keeps_exit_1(self):
        test = self.push_helper_tests(package=False, helper="VALUE = 2\n")
        module = load_module()
        module.SHADOW_PROBE = "import sys; sys.exit(4)"

        status = self.run_in_process(module, "7", "--head", self.head, "--test", test)

        self.assertEqual(status, 1, self.output)
        self.assertIn("note: the package probe failed, exit 4", self.output)
        self.assert_cleaned_up()

    def test_a_probe_that_times_out_after_a_failed_run_keeps_exit_1(self):
        test = self.push_helper_tests(package=False, helper="VALUE = 2\n")
        module = load_module()
        module.SHADOW_PROBE = "import time; time.sleep(60)"
        module.PROBE_BUDGET = 1

        status = self.run_in_process(module, "7", "--head", self.head, "--test", test)

        self.assertEqual(status, 1, self.output)
        self.assertIn("tests on base: FAILED", self.output)
        self.assertIn("note: the package probe was skipped", self.output)
        self.assertNotIn("TIMEOUT", self.output)
        self.assert_cleaned_up()

    def test_the_gate_is_read_from_the_base_config(self):
        # The head's config and the Reviewer's checkout say `false`; the base's command passes.
        self.assertIn('"false"', (self.repo / ".agents" / "config.json").read_text())
        result = self.run_helper("7", "--head", self.head, "--gate", "test_command")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("gate test_command on base: passed", result.stdout)
        self.assert_cleaned_up()

    def test_a_failing_gate_exits_1(self):
        self.set_base_config(lint_command="echo lint-ran; exit 4")
        result = self.run_helper("7", "--head", self.head, "--gate", "lint_command")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("gate lint_command on base: FAILED", result.stdout)
        self.assertIn("lint-ran", result.stdout)
        self.assert_cleaned_up()

    def test_the_gate_runs_in_the_base_worktree(self):
        marker = self.tmp / "where.txt"
        self.set_base_config(lint_command=f"pwd > {marker}; git rev-parse HEAD >> {marker}")
        result = self.run_helper("7", "--head", self.head, "--gate", "lint_command")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        where, commit = marker.read_text().split()
        self.assertTrue(Path(where).name == "base"
                        and Path(where).parent.name.startswith("review-base-"), where)
        self.assertEqual(Path(where).parent.parent.resolve(), self.tmpdir.resolve())
        self.assertEqual(commit, self.git("rev-parse", SPRINT, cwd=self.other))
        self.assert_cleaned_up()

    def test_a_placeholder_or_empty_gate_exits_3(self):
        for value in ("{{LINT_COMMAND}}", " {{LINT_COMMAND}} ", "", "   "):
            with self.subTest(value=value):
                self.set_base_config(lint_command=value)
                result = self.run_helper("7", "--head", self.head, "--gate", "lint_command")
                self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
                self.assertIn("lint_command", result.stderr)
                self.assertNotIn("on base: passed", result.stdout)
                self.assert_cleaned_up()

    def test_a_command_containing_braces_is_not_a_placeholder(self):
        for index, template in enumerate(("make test ARGS='{{x}}'", "jq '{{a: .b}}' /dev/null",
                                          "echo {{TEST_COMMAND}} extra")):
            with self.subTest(template=template):
                marker = self.tmp / f"braces-{index}.txt"
                self.set_base_config(lint_command=f"touch {marker}; true # {template}")
                result = self.run_helper("7", "--head", self.head, "--gate", "lint_command")
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertTrue(marker.exists(), "the gate never ran")
                self.assert_cleaned_up()

    def test_git_runs_no_hook(self):
        marker = self.tmp / "hook-ran"
        hook = self.repo / ".git" / "hooks" / "post-checkout"
        hook.write_text(f"#!/bin/sh\ntouch {marker}\n")
        hook.chmod(0o755)
        result = self.run_helper("7", "--head", self.head, "--test", OK_TEST)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(marker.exists())

    def test_no_ref_but_the_remote_tracking_one_changes(self):
        before = self.refs()
        result = self.run_helper("7", "--head", self.head, "--test", OK_TEST,
                                 "--gate", "test_command")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        after = self.refs()
        changed = {ref for ref in set(before) | set(after) if before.get(ref) != after.get(ref)}
        self.assertEqual(changed, {f"refs/remotes/origin/{SPRINT}"})

    def test_another_worktree_and_a_leftover_are_never_removed(self):
        leftover = self.tmpdir / "review-base-old" / "base"
        mine = self.tmp / "mine"
        self.git("worktree", "add", "--detach", str(leftover), "HEAD")
        self.git("worktree", "add", "--detach", str(mine), "HEAD")
        for args in ((), ("--test", OK_TEST)):
            with self.subTest(args=args):
                result = self.run_helper("7", "--head", self.head, *args)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                first = result.stdout.splitlines()[0]
                self.assertIn(str(leftover), first)
                self.assertNotIn(str(mine), first)
                self.assertEqual(sorted(self.worktrees()),
                                 sorted([str(self.repo), str(leftover), str(mine)]))
                self.assertTrue(leftover.is_dir() and mine.is_dir())


POLICY_MODULE = "def value():\n    return {}\n"
# A policy test file: it finds the policy module one directory up, as test_policy.py does, and
# a helper beside it by bare name, as `unittest discover -s .agents/policy/tests` allows.
POLICY_SUITE = textwrap.dedent('''\
    import sys
    import unittest
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

    import mod  # noqa: E402
    from helper_mod import LOW  # noqa: E402


    class ModTest(unittest.TestCase):
        def test_old(self):
            self.assertGreaterEqual(mod.value(), LOW)
''')
# The test a PR adds with its change to the module: it fails on the base.
POLICY_NEW_TEST = "\n    def test_new(self):\n        self.assertEqual(mod.value(), 2)\n"
POLICY_FILE = f"{POLICY_TESTS_DIR}/test_mod.py"
# A head whose new test imports a helper the same PR adds beside it (#1667), a helper that
# imports a second new one; the head also changes the helper the base has.
HELPER_SUITE = POLICY_SUITE.replace(
    "from helper_mod import LOW  # noqa: E402\n",
    "from helper_mod import LOW  # noqa: E402\nfrom helper_new import TWO  # noqa: E402\n"
) + "\n    def test_new(self):\n        self.assertEqual(mod.value(), TWO)\n"
HELPER_FILES = {f"{POLICY_TESTS_DIR}/helper_new.py":
                "from helper_deep import BASE\nTWO = BASE + 1\n",
                f"{POLICY_TESTS_DIR}/helper_deep.py": "BASE = 1\n",
                # On the base, LOW = 2 would fail test_old: the base keeps its own copy.
                f"{POLICY_TESTS_DIR}/helper_mod.py": "LOW = 2\n",
                POLICY_FILE: HELPER_SUITE}


class PolicyPathRunTest(ReviewBaseFixture):
    """A test named by its path under a dot directory runs on the base, from the base's copy
    of its file or, with --head-tests, from the head's (#1133)."""

    def push_policy_base(self, review=ABSENT):
        """Push the policy module and its tests to the base, with review_test_command set to
        `review` (ABSENT: no key), then check out a branch at it."""
        config = json.loads((self.other / ".agents" / "config.json").read_text())
        self.commit(self.other, {".agents/policy/mod.py": POLICY_MODULE.format(1),
                                 f"{POLICY_TESTS_DIR}/helper_mod.py": "LOW = 1\n",
                                 POLICY_FILE: POLICY_SUITE,
                                 ".agents/config.json": config_text(
                                     config["test_command"], config["lint_command"], review)})
        self.git("push", "origin", SPRINT, cwd=self.other)
        self.git("fetch", "origin")
        self.git("switch", "-q", "-c", "policy-head", f"origin/{SPRINT}")

    def push_policy_suite(self):
        """Push the policy module and its tests to the base, then check out a head that changes
        the module and adds a test to the file, as the Reviewer's checkout; return the head."""
        self.push_policy_base()
        head = self.commit(self.repo, {".agents/policy/mod.py": POLICY_MODULE.format(2),
                                       POLICY_FILE: POLICY_SUITE + POLICY_NEW_TEST})
        self.set_pr(SPRINT, head)
        return head

    def push_fix_round(self):
        """A fix round (#1759): on the policy base, a rejected head whose module returns 3,
        then the new head on top of it, whose module returns 2 and whose test file adds the
        test that checks it; return (rejected, head)."""
        self.push_policy_base()
        rejected = self.commit(self.repo, {".agents/policy/mod.py": POLICY_MODULE.format(3)})
        head = self.commit(self.repo, {".agents/policy/mod.py": POLICY_MODULE.format(2),
                                       POLICY_FILE: POLICY_SUITE + POLICY_NEW_TEST})
        self.set_pr(SPRINT, head)
        return rejected, head

    def test_against_runs_the_head_tests_on_the_named_commit(self):
        # #1847 AC3: the head's test file runs on the rejected head, not on the base, and each
        # result line names that commit.
        rejected, head = self.push_fix_round()
        test = f"{POLICY_FILE}:ModTest.test_new"

        result = self.run_helper("7", "--head", head, "--test", test, "--head-tests",
                                 "--against", rejected)

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(f"tests on {rejected}: FAILED, exit 1 ({test})", result.stdout)
        self.assertIn("AssertionError: 3 != 2", result.stdout)
        self.assertNotIn("on base", result.stdout)
        self.assertIn(rejected, result.stdout.splitlines()[-1])
        self.assertTrue(result.stdout.splitlines()[-1].startswith("result: "), result.stdout)
        self.assertEqual(self.git("status", "--porcelain"), "")
        self.assert_cleaned_up()

    def test_against_names_the_commit_on_a_pass_and_with_head_helpers(self):
        rejected, head = self.push_fix_round()
        old = f"{POLICY_FILE}:ModTest.test_old"

        result = self.run_helper("7", "--head", head, "--test", old, "--head-tests",
                                 "--head-helpers", "--against", rejected)

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(f"head helpers on {rejected}: none", result.stdout)
        self.assertIn(f"tests on {rejected}: passed ({old})", result.stdout)
        self.assertIn(f"result: clean, and every check passed on {rejected}", result.stdout)
        self.assertNotIn("on base", result.stdout)
        self.assert_cleaned_up()

    def test_against_a_commit_that_is_unknown_or_no_ancestor_exits_3(self):
        # #1847 AC4: refused with the reason before the merge, so no worktree is added.
        _, head = self.push_fix_round()
        unknown = "0123456789abcdef0123456789abcdef01234567"
        for against, reason in ((unknown, "not a commit of this repository"),
                                (self.conflict_head, "not an ancestor of the head"),
                                (self.head, "not an ancestor of the head")):
            with self.subTest(against=against):
                result = self.run_helper("7", "--head", head, "--test", POLICY_FILE,
                                         "--head-tests", "--against", against)
                self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
                self.assertIn(f"--against {against}", result.stderr)
                self.assertIn(reason, result.stderr)
                self.assertNotIn("merge:", result.stdout)
                self.assertNotIn("tests on", result.stdout)
                self.assert_cleaned_up()

    def push_import_error_head(self, review=ABSENT):
        """A head whose test file imports a name its change adds to the helper the base has:
        on the base, the base's helper is kept, so the test module raises ImportError while it
        loads (#1847 AC5); return the head."""
        self.push_policy_base(review)
        head = self.commit(self.repo, {
            f"{POLICY_TESTS_DIR}/helper_mod.py": "LOW = 1\nHIGH = 2\n",
            POLICY_FILE: POLICY_SUITE.replace("from helper_mod import LOW",
                                              "from helper_mod import LOW, HIGH")})
        self.set_pr(SPRINT, head)
        return head

    def assert_import_error(self, result, label="base"):
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        lines = [line for line in result.stdout.splitlines()
                 if line.startswith(f"tests on {label}: ")]
        self.assertEqual(len(lines), 1, result.stdout)
        self.assertIn("IMPORT ERROR test_mod", lines[0])
        self.assertIn("could not import", lines[0])
        self.assertIn("no assertion ran", lines[0])
        self.assertIn("cannot import name 'HIGH' from 'helper_mod'", lines[0])
        self.assertNotIn("FAILED", lines[0])
        self.assertNotIn("MISSING MODULE", lines[0])
        self.assert_cleaned_up()

    def test_an_import_error_while_a_test_module_loads_is_no_failure(self):
        # #1847 AC5: with the default command, as MISSING MODULE says for a missing module.
        head = self.push_import_error_head()

        result = self.run_helper("7", "--head", head, "--test", POLICY_FILE, "--head-tests")

        self.assert_import_error(result)

    def test_an_import_error_under_a_review_test_command_is_no_failure(self):
        # #1847 AC5: with a configured command too.
        command = (f"{shlex.quote(sys.executable)} -m unittest discover -s {POLICY_TESTS_DIR} "
                   f"-p test_mod.py # {{ids}}")
        head = self.push_import_error_head(review=command)

        result = self.run_helper("7", "--head", head, "--test", POLICY_FILE, "--head-tests")

        self.assertIn("review_test_command", result.stdout)
        self.assert_import_error(result)

    def test_an_import_error_raised_by_a_test_is_a_failure(self):
        # Only a module that cannot load is told apart: a test that raises ImportError ran.
        self.push_policy_base()
        head = self.commit(self.repo, {POLICY_FILE: POLICY_SUITE + (
            "\n    def test_new(self):\n        from helper_mod import HIGH  # noqa: F401\n")})
        self.set_pr(SPRINT, head)

        result = self.run_helper("7", "--head", head, "--test", POLICY_FILE, "--head-tests")

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(f"tests on base: FAILED, exit 1 ({POLICY_FILE})", result.stdout)
        self.assertNotIn("IMPORT ERROR", result.stdout)
        self.assert_cleaned_up()

    def push_helper_suite(self):
        """push_policy_suite, then a head commit whose test imports helpers it adds (#1667)."""
        self.push_policy_suite()
        head = self.commit(self.repo, HELPER_FILES)
        self.set_pr(SPRINT, head)
        return head

    def test_a_helper_the_head_adds_is_named_as_missing_on_the_base(self):
        head = self.push_helper_suite()
        test = f"{POLICY_FILE}:ModTest.test_new"

        result = self.run_helper("7", "--head", head, "--test", test, "--head-tests")

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(f"tests on base: MISSING MODULE helper_new ({test})", result.stdout)
        self.assertIn(f"the head adds {POLICY_TESTS_DIR}/helper_new.py", result.stdout)
        self.assertIn("--head-helpers", result.stdout)
        self.assertNotIn("tests on base: passed", result.stdout)
        self.assertNotIn("tests on base: FAILED", result.stdout)
        self.assert_cleaned_up()

    def test_head_helpers_run_the_new_helpers_with_the_base_code(self):
        head = self.push_helper_suite()

        result = self.run_helper("7", "--head", head, "--test", POLICY_FILE, "--head-tests",
                                 "--head-helpers")

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(f"head helpers on base: {POLICY_TESTS_DIR}/helper_new.py "
                      f"{POLICY_TESTS_DIR}/helper_deep.py", result.stdout)
        self.assertIn(f"tests on base: FAILED, exit 1 ({POLICY_FILE})", result.stdout)
        self.assertIn("Ran 2 tests", result.stdout)
        self.assertIn("AssertionError: 1 != 2", result.stdout)
        self.assertIn("FAIL: test_new", result.stdout)
        self.assertNotIn("FAIL: test_old", result.stdout)
        self.assertNotIn("MISSING MODULE", result.stdout)
        self.assertEqual(self.git("status", "--porcelain"), "")
        self.assert_cleaned_up()

    def test_head_helpers_copy_nothing_the_base_has(self):
        head = self.push_policy_suite()

        result = self.run_helper("7", "--head", head, "--test", POLICY_FILE, "--head-tests",
                                 "--head-helpers")

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("head helpers on base: none", result.stdout)
        self.assertIn("AssertionError: 1 != 2", result.stdout)
        self.assert_cleaned_up()

    def test_a_test_the_head_adds_fails_on_the_base_with_head_tests(self):
        head = self.push_policy_suite()
        test = f"{POLICY_FILE}:ModTest.test_new"

        result = self.run_helper("7", "--head", head, "--test", test, "--head-tests")

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(f"tests on base: FAILED, exit 1 ({test})", result.stdout)
        self.assertIn("AssertionError: 1 != 2", result.stdout)
        self.assertEqual(self.git("status", "--porcelain"), "")
        self.assert_cleaned_up()

    def test_the_head_copy_runs_every_test_of_the_file(self):
        head = self.push_policy_suite()

        result = self.run_helper("7", "--head", head, "--test", POLICY_FILE, "--head-tests")

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("Ran 2 tests", result.stdout)
        self.assertIn("failures=1", result.stdout)
        self.assert_cleaned_up()

    def test_without_head_tests_the_base_copy_runs(self):
        head = self.push_policy_suite()
        old = f"{POLICY_FILE}:ModTest.test_old"

        result = self.run_helper("7", "--head", head, "--test", old, "--test", OK_TEST)

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(f"tests on base: passed ({old} {OK_TEST})", result.stdout)
        result = self.run_helper("7", "--head", head, "--test", f"{POLICY_FILE}:ModTest.test_new")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("has no attribute 'test_new'", result.stdout)
        self.assert_cleaned_up()

    def test_a_head_file_that_is_a_symlink_is_refused(self):
        self.push_policy_suite()
        link = self.repo / POLICY_TESTS_DIR / "test_link.py"
        link.symlink_to("../../../README.md")
        self.git("add", f"{POLICY_TESTS_DIR}/test_link.py")
        self.git("commit", "-q", "-m", "a symlink")
        head = self.git("rev-parse", "HEAD")
        self.set_pr(SPRINT, head)
        # The Reviewer's working file is a regular file; the head's tree holds the symlink.
        link.unlink()
        link.write_text(SAMPLE_TESTS)

        result = self.run_helper("7", "--head", head, "--test",
                                 f"{POLICY_TESTS_DIR}/test_link.py", "--head-tests")

        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
        self.assertIn("not a regular file", result.stderr)
        self.assertNotIn("tests on base", result.stdout)
        self.assert_cleaned_up()

    def test_a_test_path_needs_the_checkout_top_level(self):
        head = self.push_policy_suite()

        result = self.run_helper("7", "--head", head, "--test", "policy/tests/test_mod.py",
                                 cwd=self.repo / ".agents")

        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
        self.assertIn("top level", result.stderr)
        self.assert_cleaned_up()


class ReviewerAllowlistTest(unittest.TestCase):
    """The Reviewer runs the base's copy of the helper with a test path; no other command
    becomes allowed (#1133, template ADRs 0016 and 0026)."""

    SHA = "0123456789abcdef0123456789abcdef01234567"
    COPY = "python3 /tmp/tmp.Ef34Gh/review_base.py 149 --head " + SHA

    def decide(self, command):
        return policy.evaluate(command, {}, agent="reviewer", project=None).action

    def test_the_base_copy_with_a_test_path_is_allowed(self):
        for line in (
                f"{self.COPY} --test .agents/policy/tests/test_policy.py:PolicyTest.test_x "
                f"--head-tests",
                f"{self.COPY} --test .agents/policy/tests/test_policy.py --timeout 570",
                f"{self.COPY} --test .agents/policy/tests/test_policy.py:PolicyTest "
                f"--test tests.test_x.T.test_y --head-tests --gate test_command",
                f"{self.COPY} --test .agents/policy/tests/test_policy.py --head-tests "
                f"--head-helpers"):
            with self.subTest(line=line):
                self.assertEqual(self.decide(line), "allow")

    def test_no_other_form_becomes_allowed(self):
        for line in (
                f"python3 scripts/review_base.py 149 --head {self.SHA} "
                f"--test .agents/policy/tests/test_policy.py --head-tests",
                f"python3 .agents/policy/review_base.py 149 --head {self.SHA}",
                "python3 .agents/policy/tests/test_policy.py",
                f"{self.COPY} --test .agents/policy/tests/test_policy.py --head-tests "
                f"> .agents/policy/tests/out.txt",
                f"{self.COPY} --test $(git show HEAD:x)",
                "cp .agents/policy/tests/test_policy.py /tmp/tmp.Ef34Gh/test_policy.py",
                "git show HEAD:.agents/policy/tests/test_policy.py "
                "> .agents/policy/tests/test_policy.py",
                "git worktree add /tmp/tmp.Ef34Gh/base origin/dev"):
            with self.subTest(line=line):
                self.assertEqual(self.decide(line), "deny")


class RemovalTest(ReviewBaseFixture):
    """The worktree and the temporary directory go on every exit path (Decision 6)."""

    def test_after_an_exception(self):
        module = load_module()
        with mock.patch.object(module, "run_in_group", side_effect=RuntimeError("boom")):
            status = self.run_in_process(module, "7", "--head", self.head, "--test", OK_TEST)
        self.assertEqual(status, 3)
        self.assertIn("boom", self.output)
        self.assert_cleaned_up()

    def test_after_the_time_bound_kills_the_process_group(self):
        pidfile = self.tmp / "child.pid"
        self.set_base_config(lint_command=f"sleep 300 & echo $! > {pidfile}; wait")
        module = load_module()
        real_run_in_group = module.run_in_group

        def bound_from_the_gate_start(run, command, cwd, output, step):
            # The bound starts counting when the gate starts, not when the run does, so
            # how long the fetch and the worktree add took cannot decide the outcome.
            run.deadline = run.clock() + module.RESERVE + GATE_BOUND
            return real_run_in_group(run, command, cwd, output, step)

        started = time.monotonic()
        with mock.patch.object(module, "run_in_group", bound_from_the_gate_start):
            status = self.run_in_process(module, "7", "--head", self.head,
                                         "--gate", "lint_command", "--timeout", "30")
        self.assertEqual(status, 2)
        self.assertTrue(pidfile.exists(), "the gate never started")
        self.assertLess(time.monotonic() - started, 120)
        self.assertIn("TIMEOUT", self.output)
        self.assertIn("running lint_command on the base", self.output)
        self.assertNotIn("on base: passed", self.output)
        self.assert_cleaned_up()
        pid = int(pidfile.read_text())
        deadline = time.monotonic() + 120  # a hang guard: the child is killed with the group
        while time.monotonic() < deadline:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                break
            time.sleep(0.05)
        else:
            self.fail(f"the gate's child {pid} outlived the bound")

    def test_a_failed_removal_exits_3_naming_the_path(self):
        if os.geteuid() == 0:
            self.skipTest("root removes read-only directories")
        self.set_base_config(lint_command="mkdir locked && touch locked/f && chmod 555 locked")
        result = self.run_helper("7", "--head", self.head, "--gate", "lint_command")

        def unlock():
            for locked in self.tmpdir.glob("review-base-*/base/locked"):
                locked.chmod(0o755)
        self.addCleanup(unlock)
        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
        self.assertIn("gate lint_command on base: passed", result.stdout)
        leftovers = list(self.tmpdir.glob("review-base-*/base"))
        self.assertEqual(len(leftovers), 1)
        self.assertIn(str(leftovers[0]), result.stdout + result.stderr)

    def test_after_a_signal(self):
        marker = self.tmp / "started"
        self.set_base_config(lint_command=f"touch {marker}; sleep 300")
        for signum in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            with self.subTest(signal=signum.name):
                marker.unlink(missing_ok=True)
                process = subprocess.Popen(
                    [sys.executable, str(SCRIPT), "7", "--head", self.head,
                     "--gate", "lint_command"],
                    cwd=self.repo, env=self.env, stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE, text=True)
                # Wait for the event: the marker, or the helper ending without writing it.
                while not marker.exists() and process.poll() is None:
                    time.sleep(0.05)
                self.assertTrue(marker.exists(), "the gate never started")
                process.send_signal(signum)
                out, err = process.communicate(timeout=60)
                self.assertEqual(process.returncode, 3, out + err)
                self.assertIn(signum.name, err)
                self.assertNotIn("on base: passed", out)
                self.assert_cleaned_up()


class ImportReportTest(unittest.TestCase):
    """The helper-directory test failed on one macOS host only (#549): its failure message
    carries the report that tells the causes apart from one run."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.root = self.tmp / "root"
        (self.root / "tests").mkdir(parents=True)
        (self.root / "tests" / "test_x.py").write_text("VALUE = 1\n")
        self.env = {name: value for name, value in os.environ.items() if name != "PYTHONPATH"}

    def test_it_names_the_platform_the_paths_and_their_real_paths(self):
        # #746: a `tests` package in the interpreter's site-packages (planted here) must not
        # reach this test, so its namespace directory has a name no distribution installs.
        shadow = self.tmp / "site" / "tests"
        shadow.mkdir(parents=True)
        (shadow / "__init__.py").write_text("")
        (self.root / UNSHADOWED_DIR).mkdir()
        (self.root / UNSHADOWED_DIR / "test_x.py").write_text("VALUE = 1\n")
        env = dict(self.env, TMPDIR=str(self.tmp), PYTHONPATH=str(self.tmp / "site"))
        report = import_report(env, self.root, f"{UNSHADOWED_DIR}.test_x.C.m")
        for text in (sys.platform, platform.platform(), sys.version.split()[0],
                     f"TMPDIR: {self.tmp}", f"root (copy of {self.root}): ",
                     f"import {UNSHADOWED_DIR}.test_x: ok",
                     os.path.realpath(tempfile.gettempdir())):
            self.assertIn(text, report)

    def test_it_runs_in_a_copy_under_tmpdir_and_removes_it(self):
        report = import_report(dict(self.env, TMPDIR=str(self.tmp)), self.root, "tests.test_x.C.m")
        self.assertIn(f"-> {os.path.realpath(self.tmp)}/review-base-report-", report)
        self.assertEqual([p.name for p in self.tmp.iterdir()], ["root"])

    def test_it_returns_error_text_when_its_child_fails(self):
        with mock.patch.object(subprocess, "run", side_effect=subprocess.TimeoutExpired("x", 60)):
            report = import_report(self.env, self.root, "tests.test_x.C.m")
        self.assertIn("import report (#549) failed: TimeoutExpired", report)

    def test_a_passing_base_run_does_not_build_the_report(self):
        passed = subprocess.CompletedProcess([], 0, "out", "err")
        with mock.patch(f"{__name__}.import_report", side_effect=AssertionError("called")):
            assert_helper_passed(self, passed, self.env, self.root, "tests.test_x.C.m")

    def test_a_failed_base_run_appends_the_report(self):
        failed = subprocess.CompletedProcess([], 1, "out", "err")
        with mock.patch(f"{__name__}.import_report", return_value="REPORT"):
            with self.assertRaises(self.failureException) as raised:
                assert_helper_passed(self, failed, self.env, self.root, "tests.test_x.C.m")
        self.assertIn("outerrREPORT", str(raised.exception))

    def test_it_names_a_regular_package_that_shadows_the_test_directory(self):
        # A `tests/__init__.py` anywhere on sys.path (a site-packages that installed one) wins
        # over the namespace package of a `tests` directory without one (PEP 420).
        shadow = self.tmp / "site" / "tests"
        shadow.mkdir(parents=True)
        (shadow / "__init__.py").write_text("")
        env = dict(self.env, PYTHONPATH=str(self.tmp / "site"))
        report = import_report(env, self.root, "tests.test_x.C.m")
        self.assertIn(f"tests: {shadow / '__init__.py'}", report)
        self.assertIn("import tests.test_x: ModuleNotFoundError", report)


if __name__ == "__main__":
    unittest.main()
