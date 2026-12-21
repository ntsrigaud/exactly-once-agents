"""Tests for .agents/policy/process_liveness.py, the one reader of whether a process runs (#1217).

With /proc (Linux) the reader reads /proc and never runs ps; without it (macOS, and here a root
that points at a missing directory) it runs the system ps. A ps that cannot tell (not found, timed
out, an error exit) answers unknown, never "not running".

Run: python3 -m unittest discover -s .agents/policy/tests -p 'test_process_liveness.py' -v
"""
import ast
import errno
import os
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[3]
POLICY_DIR = REPO_ROOT / ".agents" / "policy"
sys.path.insert(0, str(POLICY_DIR))

import process_liveness  # noqa: E402
import role_binding  # noqa: E402
import session_guard  # noqa: E402

PROC = Path("/proc")
HAS_PROC = (PROC / "self" / "stat").exists()
NO_PROC = "needs /proc (Linux)"
PS = shutil.which("ps", path=os.pathsep.join(("/bin", "/usr/bin")))
NO_PS = "needs the system ps in /bin or /usr/bin"


def wait_for(predicate, seconds=10):
    deadline = time.monotonic() + seconds
    while not predicate() and time.monotonic() < deadline:
        time.sleep(0.05)
    return predicate()


def failed_ps(returncode, stderr):
    return subprocess.CompletedProcess(["ps"], returncode, stdout="", stderr=stderr)


class ProcessTestCase(unittest.TestCase):

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.missing = Path(temp.name) / "no-proc"

    def sleeper(self):
        """A process that sleeps, killed and reaped after the test."""
        process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"],
                                   start_new_session=True)
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)
        return process

    def ended(self):
        """The pid of a process that ran and was reaped."""
        process = subprocess.Popen([sys.executable, "-c", "pass"])
        process.wait()
        return process.pid

    def zombie(self):
        """A killed child not yet reaped: a zombie, no running process."""
        process = self.sleeper()
        process.kill()
        self.assertTrue(wait_for(lambda: self.state(process.pid).startswith("Z")))
        return process

    def state(self, pid):
        if HAS_PROC:
            try:
                stat = (PROC / str(pid) / "stat").read_text()
            except OSError:
                return ""
            return stat[stat.rfind(")") + 2:].split()[0]
        result = subprocess.run([PS, "-o", "stat=", "-p", str(pid)], capture_output=True,
                                text=True, timeout=10)
        return result.stdout.strip()


class AnswerValuesTest(unittest.TestCase):

    def test_the_three_answers_are_distinct(self):
        self.assertIs(process_liveness.RUNNING, True)
        self.assertIs(process_liveness.NOT_RUNNING, False)
        self.assertIsNone(process_liveness.UNKNOWN)

    def test_has_proc_follows_the_root_it_is_given(self):
        with tempfile.TemporaryDirectory() as temp:
            self.assertFalse(process_liveness.has_proc(Path(temp) / "no-proc"))
        self.assertEqual(process_liveness.has_proc(PROC), (PROC / "self").exists())
        self.assertEqual(process_liveness.has_proc(), (PROC / "self").exists())


@unittest.skipUnless(HAS_PROC, NO_PROC)
class WithProcTest(ProcessTestCase):
    """With /proc the answer comes from /proc/<pid>/stat, and ps never runs."""

    def setUp(self):
        super().setUp()
        patcher = mock.patch.object(process_liveness.subprocess, "run",
                                    side_effect=AssertionError("ps ran on a host with /proc"))
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_a_running_process_is_running(self):
        process = self.sleeper()
        self.assertIs(process_liveness.running(process.pid, PROC), process_liveness.RUNNING)
        self.assertIs(process_liveness.running(os.getpid(), PROC), process_liveness.RUNNING)

    def test_an_ended_process_or_a_zombie_is_not_running(self):
        self.assertIs(process_liveness.running(self.ended(), PROC),
                      process_liveness.NOT_RUNNING)
        zombie = self.zombie()
        self.assertIs(process_liveness.running(zombie.pid, PROC), process_liveness.NOT_RUNNING)

    def test_a_value_that_is_no_pid_is_not_running(self):
        for value in (None, 0, -1, True, "1", 1.5):
            with self.subTest(value=value):
                self.assertIs(process_liveness.running(value, PROC),
                              process_liveness.NOT_RUNNING)

    def test_the_same_process_needs_its_stat_start_time(self):
        process = self.sleeper()
        stat = (PROC / str(process.pid) / "stat").read_text()
        ticks = stat[stat.rfind(")") + 2:].split()[19]
        self.assertIs(process_liveness.same_process(process.pid, ticks, PROC),
                      process_liveness.RUNNING)
        self.assertIs(process_liveness.same_process(process.pid, ticks + "0", PROC),
                      process_liveness.NOT_RUNNING)
        self.assertIs(process_liveness.same_process(process.pid, None, PROC),
                      process_liveness.NOT_RUNNING)
        process.kill()
        process.wait()
        self.assertIs(process_liveness.same_process(process.pid, ticks, PROC),
                      process_liveness.NOT_RUNNING)

    def test_stat_fields_are_the_fields_after_the_command_name(self):
        fields = process_liveness.stat_fields(os.getpid(), PROC)
        self.assertEqual(int(fields[2]), os.getpgid(0))
        self.assertIsNone(process_liveness.stat_fields(self.ended(), PROC))


@unittest.skipUnless(PS, NO_PS)
class WithoutProcTest(ProcessTestCase):
    """Without /proc (a root that points at a missing directory, as on macOS) the answer comes
    from the system ps."""

    def test_a_running_process_is_running(self):
        process = self.sleeper()
        self.assertIs(process_liveness.running(process.pid, self.missing),
                      process_liveness.RUNNING)

    def test_an_ended_process_or_a_zombie_is_not_running(self):
        self.assertIs(process_liveness.running(self.ended(), self.missing),
                      process_liveness.NOT_RUNNING)
        zombie = self.zombie()
        self.assertIs(process_liveness.running(zombie.pid, self.missing),
                      process_liveness.NOT_RUNNING)

    def test_a_value_that_is_no_pid_is_not_running_and_runs_no_ps(self):
        with mock.patch.object(process_liveness.subprocess, "run",
                               side_effect=AssertionError("ps ran for no pid")):
            for value in (None, 0, -1, True, "1"):
                with self.subTest(value=value):
                    self.assertIs(process_liveness.running(value, self.missing),
                                  process_liveness.NOT_RUNNING)

    def test_the_same_process_needs_its_ps_start_time(self):
        process = self.sleeper()
        start = process_liveness.ps_fields(process.pid)[2]
        older = process_liveness.ps_fields(1)[2]
        self.assertNotEqual(start, older)
        self.assertIs(process_liveness.same_process(process.pid, start, self.missing),
                      process_liveness.RUNNING)
        self.assertIs(process_liveness.same_process(process.pid, older, self.missing),
                      process_liveness.NOT_RUNNING)
        self.assertIs(process_liveness.same_process(process.pid, None, self.missing),
                      process_liveness.NOT_RUNNING)
        process.kill()
        process.wait()
        self.assertIs(process_liveness.same_process(process.pid, start, self.missing),
                      process_liveness.NOT_RUNNING)

    def test_ps_prints_the_line_or_nothing_for_a_process_it_does_not_list(self):
        process = self.sleeper()
        self.assertEqual(process_liveness.ps(process.pid, "pgid"), str(os.getpgid(process.pid)))
        self.assertEqual(process_liveness.ps(self.ended(), "pgid"), "")
        fields = process_liveness.ps_fields(process.pid)
        self.assertEqual(fields[1], os.getpgid(process.pid))
        self.assertEqual(process_liveness.ps_fields(self.ended()), ())


class FailingPsTest(ProcessTestCase):
    """A ps that cannot tell answers unknown: not found, timed out, unable to start, or an error
    exit. Never "not running", which would let a caller clean or signal on a guess."""

    def assert_unknown(self, pid=4242):
        self.assertIsNone(process_liveness.ps(pid, "stat"))
        self.assertIsNone(process_liveness.ps_fields(pid))
        self.assertIs(process_liveness.running(pid, self.missing), process_liveness.UNKNOWN)
        self.assertIs(process_liveness.same_process(pid, "start", self.missing),
                      process_liveness.UNKNOWN)

    def test_no_ps_is_unknown(self):
        with mock.patch.object(process_liveness.shutil, "which", return_value=None):
            self.assert_unknown()

    def test_a_timed_out_ps_is_unknown(self):
        timeout = subprocess.TimeoutExpired(["ps"], process_liveness.PS_TIMEOUT)
        with mock.patch.object(process_liveness.shutil, "which", return_value="/bin/ps"), \
                mock.patch.object(process_liveness.subprocess, "run", side_effect=timeout):
            self.assert_unknown()

    def test_a_ps_that_cannot_start_is_unknown(self):
        with mock.patch.object(process_liveness.shutil, "which", return_value="/bin/ps"), \
                mock.patch.object(process_liveness.subprocess, "run",
                                  side_effect=PermissionError("denied")):
            self.assert_unknown()

    def test_an_error_exit_is_unknown(self):
        for returncode, stderr in ((1, "ps: illegal option\n"), (2, ""), (-9, "")):
            with self.subTest(returncode=returncode), \
                    mock.patch.object(process_liveness.shutil, "which", return_value="/bin/ps"), \
                    mock.patch.object(process_liveness.subprocess, "run",
                                      return_value=failed_ps(returncode, stderr)):
                self.assert_unknown()

    def test_an_unreadable_line_is_unknown(self):
        listed = subprocess.CompletedProcess(["ps"], 0, stdout="S notanumber\n", stderr="")
        with mock.patch.object(process_liveness.shutil, "which", return_value="/bin/ps"), \
                mock.patch.object(process_liveness.subprocess, "run", return_value=listed):
            self.assertIsNone(process_liveness.ps_fields(4242))
            self.assertIs(process_liveness.running(4242, self.missing), process_liveness.UNKNOWN)

    def test_ps_runs_from_the_system_directories_in_the_c_locale_and_utc(self):
        listed = subprocess.CompletedProcess(["ps"], 0, stdout="S 7 Mon Jan  1 00:00:00 2026\n",
                                             stderr="")
        with mock.patch.object(process_liveness.shutil, "which",
                               return_value="/bin/ps") as which, \
                mock.patch.object(process_liveness.subprocess, "run",
                                  return_value=listed) as run:
            self.assertEqual(process_liveness.ps_fields(4242),
                             ("S", 7, "Mon Jan 1 00:00:00 2026"))
        which.assert_called_once_with("ps", path=os.pathsep.join(("/bin", "/usr/bin")))
        command = run.call_args.args[0]
        self.assertEqual(command, ["/bin/ps", "-o", "stat=", "-o", "pgid=", "-o", "lstart=",
                                   "-p", "4242"])
        self.assertEqual(run.call_args.kwargs["env"],
                         {"LC_ALL": "C", "TZ": "UTC", "PATH": "/bin" + os.pathsep + "/usr/bin"})
        self.assertEqual(run.call_args.kwargs["timeout"], process_liveness.PS_TIMEOUT)


class HiddenProcessTest(ProcessTestCase):
    """Before a ps that lists no process reads as "not running", os.kill(pid, 0) confirms it: a
    sandboxed or restricted ps (macOS) may exit 1, silent, for a process it cannot see. Gone
    (ProcessLookupError) is not running; not permitted (PermissionError), or a probe that
    succeeds, is running, with no start identity to compare; any other error is unknown."""

    def answers(self, **kill):
        """(running, same_process) of pid 4242 when ps lists nothing and os.kill does `kill`."""
        with mock.patch.object(process_liveness.shutil, "which", return_value="/bin/ps"), \
                mock.patch.object(process_liveness.subprocess, "run",
                                  return_value=failed_ps(1, "")), \
                mock.patch.object(process_liveness.os, "kill", **kill) as probe:
            found = (process_liveness.running(4242, self.missing),
                     process_liveness.same_process(4242, "start", self.missing))
        probe.assert_called_with(4242, 0)
        return found

    def test_a_process_that_is_gone_is_not_running(self):
        running, same = self.answers(side_effect=ProcessLookupError())
        self.assertIs(running, process_liveness.NOT_RUNNING)
        self.assertIs(same, process_liveness.NOT_RUNNING)

    def test_a_process_the_caller_may_not_signal_runs_with_no_identity_to_compare(self):
        running, same = self.answers(side_effect=PermissionError())
        self.assertIs(running, process_liveness.RUNNING)
        self.assertIs(same, process_liveness.UNKNOWN)

    def test_a_process_ps_hides_but_the_probe_finds_runs_with_no_identity_to_compare(self):
        running, same = self.answers(return_value=None)
        self.assertIs(running, process_liveness.RUNNING)
        self.assertIs(same, process_liveness.UNKNOWN)

    def test_any_other_probe_error_is_unknown(self):
        for error in (OSError(errno.EINVAL, "invalid argument"), OverflowError("too large")):
            with self.subTest(error=error):
                running, same = self.answers(side_effect=error)
                self.assertIs(running, process_liveness.UNKNOWN)
                self.assertIs(same, process_liveness.UNKNOWN)

    def test_a_listed_process_or_a_failing_ps_runs_no_probe(self):
        listed = subprocess.CompletedProcess(["ps"], 0, stdout="S 7 Mon Jan  1 00:00:00 2026\n",
                                             stderr="")
        for result, answer in ((listed, process_liveness.RUNNING),
                               (failed_ps(2, ""), process_liveness.UNKNOWN)):
            with self.subTest(returncode=result.returncode), \
                    mock.patch.object(process_liveness.shutil, "which", return_value="/bin/ps"), \
                    mock.patch.object(process_liveness.subprocess, "run", return_value=result), \
                    mock.patch.object(process_liveness.os, "kill",
                                      side_effect=AssertionError("probed")):
                self.assertIs(process_liveness.running(4242, self.missing), answer)

    @unittest.skipUnless(PS, NO_PS)
    def test_a_real_ended_process_is_still_not_running(self):
        self.assertIs(process_liveness.running(self.ended(), self.missing),
                      process_liveness.NOT_RUNNING)


class RoleBindingWithoutProcTest(ProcessTestCase):
    """Role binding reads whether its launcher runs, and the hook's ancestors, through the
    shared reader: without /proc (session_guard.PROC at a missing directory, as on macOS) a
    live launcher binds its role as on Linux (AC1)."""

    def setUp(self):
        super().setUp()
        patcher = mock.patch.object(session_guard, "PROC", self.missing)
        patcher.start()
        self.addCleanup(patcher.stop)

    def listing(self, stdout):
        """ps answering `stdout` for every pid, from the system directories."""
        result = subprocess.CompletedProcess(["ps"], 0 if stdout else 1, stdout=stdout,
                                             stderr="")
        return (mock.patch.object(process_liveness.shutil, "which", return_value="/bin/ps"),
                mock.patch.object(process_liveness.subprocess, "run", return_value=result))

    def test_the_launcher_is_read_through_ps(self):
        # A pid /proc lacks: only the shared reader's ps can call it alive.
        which, run = self.listing("S 7 Mon Jan  1 00:00:00 2026\n")
        with which, run:
            self.assertIs(role_binding._pid_alive(self.ended()), True)

    def test_a_failing_ps_never_reads_the_launcher_alive(self):
        for result in (failed_ps(2, ""), failed_ps(1, "ps: no access\n")):
            with self.subTest(returncode=result.returncode), \
                    mock.patch.object(process_liveness.shutil, "which", return_value="/bin/ps"), \
                    mock.patch.object(process_liveness.subprocess, "run", return_value=result):
                self.assertIsNone(role_binding._pid_alive(os.getpid()))

    def test_a_launcher_that_cannot_be_told_binds_nothing_and_says_so(self):
        # Unknown is not "not alive": the deny names it, so a macOS run is easy to diagnose.
        environment = {"AGENT_ROLE": "reviewer", "AGENT_LAUNCH_ID": "a" * 16,
                       "AGENTS_HOOK_ROOT": str(REPO_ROOT)}
        with mock.patch.dict(os.environ, environment), \
                mock.patch.object(role_binding, "_git_common_dir", return_value=Path(".")), \
                mock.patch.object(role_binding, "_launch_record",
                                  return_value={"launcher_pid": os.getppid()}), \
                mock.patch.object(process_liveness.shutil, "which", return_value=None):
            role, reason = role_binding.bind_role(".", str(POLICY_DIR / "adapter_grok.py"))
        self.assertIsNone(role)
        self.assertIn("cannot be told", reason)
        self.assertNotIn("is not alive", reason)

    @unittest.skipUnless(PS, NO_PS)
    def test_a_live_and_an_ended_launcher(self):
        self.assertIs(role_binding._pid_alive(os.getpid()), True)
        self.assertFalse(role_binding._pid_alive(self.ended()))

    @unittest.skipUnless(PS, NO_PS)
    def test_the_ancestors_come_from_ps(self):
        found = session_guard.ancestors(os.getpid())
        self.assertIn(os.getpid(), found)
        self.assertIn(os.getppid(), found)

    def test_a_failing_ps_ends_the_ancestors_at_the_pid(self):
        with mock.patch.object(process_liveness.shutil, "which", return_value=None):
            self.assertEqual(session_guard.ancestors(os.getpid()), {os.getpid()})

    @unittest.skipUnless(PS, NO_PS)
    def test_a_live_launcher_binds_its_role(self):
        launcher = os.getppid()
        environment = {"AGENT_ROLE": "reviewer", "AGENT_LAUNCH_ID": "a" * 16,
                       "AGENTS_HOOK_ROOT": str(REPO_ROOT)}
        with mock.patch.dict(os.environ, environment), \
                mock.patch.object(role_binding, "_git_common_dir", return_value=Path(".")), \
                mock.patch.object(role_binding, "_launch_record",
                                  return_value={"launcher_pid": launcher}):
            self.assertEqual(role_binding.bind_role(".", str(POLICY_DIR / "adapter_grok.py")),
                             ("reviewer", None))


# Calls that load a module by name or by path, and the sys.path methods that add to the path.
LOADERS = {"import_module", "__import__", "spec_from_file_location", "SourceFileLoader",
           "run_path"}
PATH_METHODS = {"insert", "append", "extend"}


def _scripts_path(node):
    """Whether `node` is a string constant with a `scripts` path component."""
    return (isinstance(node, ast.Constant) and isinstance(node.value, str)
            and "scripts" in re.split(r"[\\/]", node.value))


def _is_sys_path(node):
    return (isinstance(node, ast.Attribute) and node.attr == "path"
            and isinstance(node.value, ast.Name) and node.value.id == "sys")


SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)


def _own_nodes(scope):
    """The nodes of `scope` (a module or a function), without those of the functions in it."""
    stack = list(ast.iter_child_nodes(scope))
    while stack:
        node = stack.pop()
        yield node
        if not isinstance(node, SCOPES):
            stack.extend(ast.iter_child_nodes(node))


def _refers(node, held):
    """Whether `node` holds a `scripts` path constant or a name in `held`."""
    return any(_scripts_path(sub) or (isinstance(sub, ast.Name) and sub.id in held)
               for sub in ast.walk(node))


def _held(nodes, held):
    """`held` and every name `nodes` assign from a `scripts` path or from a held name."""
    held = set(held)
    assignments = []
    for node in nodes:
        if isinstance(node, ast.Assign):
            assignments.append((node.targets, node.value))
        elif isinstance(node, (ast.AnnAssign, ast.AugAssign, ast.NamedExpr)) and node.value:
            assignments.append(([node.target], node.value))
    grown = True
    while grown:
        grown = False
        for targets, value in assignments:
            if _refers(value, held):
                for target in targets:
                    for sub in ast.walk(target):
                        if isinstance(sub, ast.Name) and sub.id not in held:
                            held.add(sub.id)
                            grown = True
    return held


def scripts_uses(source, scripts):
    """[(line, what)] of each way `source` reaches scripts/: an import of a module or package
    named in `scripts` (or of `scripts` itself), by statement or by name through import_module
    or __import__, and a sys.path change or module load by path that refers to a `scripts`
    path, written in place or held by a name assigned from one on an earlier line (in the same
    function, or at module level)."""
    tree = ast.parse(source)
    module = list(_own_nodes(tree))
    module_held = _held(module, ())
    scopes = [(module, module_held)]
    for node in ast.walk(tree):
        if isinstance(node, SCOPES):
            nodes = list(_own_nodes(node))
            scopes.append((nodes, _held(nodes, module_held)))
    found = []
    for nodes, held in scopes:
        found += _scripts_uses(nodes, held, scripts)
    return sorted(found)


def _scripts_uses(nodes, held, scripts):
    def refers(node):
        return _refers(node, held)

    found = []
    for node in nodes:
        names = []
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and not node.level:
            names = [node.module]
        elif isinstance(node, ast.Call):
            func = node.func
            called = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)
            args = [*node.args, *(keyword.value for keyword in node.keywords)]
            on_path = (isinstance(func, ast.Attribute) and func.attr in PATH_METHODS
                       and _is_sys_path(func.value))
            if (on_path or called in LOADERS) and any(refers(arg) for arg in args):
                found.append((node.lineno, f"{called} of a scripts/ path"))
            if (called in ("import_module", "__import__") and args
                    and isinstance(args[0], ast.Constant) and isinstance(args[0].value, str)):
                names = [args[0].value]
        elif isinstance(node, (ast.Assign, ast.AugAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if any(_is_sys_path(sub) for target in targets for sub in ast.walk(target)) \
                    and refers(node.value):
                found.append((node.lineno, "sys.path set to a scripts/ path"))
        for name in names:
            top = name.split(".")[0]
            if top == "scripts" or top in scripts:
                found.append((node.lineno, f"imports {name}"))
    return found


class PolicyImportsTest(unittest.TestCase):
    """The policy is a runtime-neutral core that projects copy without scripts/: no module under
    .agents/policy/ imports from scripts/ (AC5). Its tests load the scripts they test and are not
    part of that core."""

    def modules(self):
        return sorted(path for path in POLICY_DIR.rglob("*.py")
                      if "tests" not in path.relative_to(POLICY_DIR).parts)

    def test_the_shared_reader_is_a_policy_module(self):
        self.assertIn(POLICY_DIR / "process_liveness.py", self.modules())

    def scripts_names(self):
        """The names a module of scripts/ imports by: its module stems and its packages (lib)."""
        root = REPO_ROOT / "scripts"
        names = {path.stem for path in root.rglob("*.py")}
        names |= {path.name for path in root.iterdir() if (path / "__init__.py").is_file()}
        return names - {path.stem for path in self.modules()}

    def test_no_policy_module_imports_from_scripts(self):
        scripts = self.scripts_names()
        for path in self.modules():
            with self.subTest(module=path.name):
                self.assertEqual(scripts_uses(path.read_text(encoding="utf-8"), scripts), [])

    def test_the_guard_catches_each_planted_way_to_reach_scripts(self):
        # Planted in a temporary directory, never in the repository: each must be caught.
        planted = {
            "direct.py": "import agent_launch\n",
            "package.py": "from lib import owns\n",
            "dotted.py": "import scripts.agent_launch\n",
            "variable.py": textwrap.dedent("""\
                import sys
                from pathlib import Path
                ROOT = Path(__file__).resolve().parents[2]
                SCRIPTS = ROOT / "scripts"
                HERE = SCRIPTS / "lib"
                sys.path.insert(0, str(HERE))
                """),
            "slice.py": textwrap.dedent("""\
                import sys
                where = "../../scripts/"
                sys.path[:0] = [where]
                """),
            "import_module.py": textwrap.dedent("""\
                import importlib
                launch = importlib.import_module("agent_launch")
                """),
            "dunder.py": "launch = __import__('lib.owns')\n",
            "spec.py": textwrap.dedent("""\
                import importlib.util
                place = "scripts"
                spec = importlib.util.spec_from_file_location("x", place + "/agent_launch.py")
                """),
        }
        clean = textwrap.dedent("""\
            import importlib
            import sys
            from pathlib import Path
            sys.path.insert(0, str(Path(__file__).resolve().parent))
            HINT = "run python3 scripts/agents_clean.py --check"
            policy = importlib.import_module("policy")
            """)
        scripts = self.scripts_names()
        with tempfile.TemporaryDirectory() as temp:
            for name, source in {**planted, "clean.py": clean}.items():
                (Path(temp) / name).write_text(source, encoding="utf-8")
            for name in planted:
                with self.subTest(planted=name):
                    found = scripts_uses((Path(temp) / name).read_text(encoding="utf-8"),
                                         scripts)
                    self.assertNotEqual(found, [], f"{name} reaches scripts/ unseen")
            self.assertEqual(scripts_uses((Path(temp) / "clean.py").read_text(encoding="utf-8"),
                                          scripts), [])

    def test_the_docstring_states_the_answer_values(self):
        doc = process_liveness.__doc__
        for answer in ("running", "not running", "unknown"):
            with self.subTest(answer=answer):
                self.assertIn(answer, doc)
        self.assertIn("scripts/agent_launch.py", doc)

    def test_the_docstring_names_its_four_users(self):
        doc = " ".join(process_liveness.__doc__.split())
        for user in ("the role launcher (scripts/agent_launch.py)",
                     "role binding (role_binding.py)", "the janitor (scripts/agents_clean.py)",
                     "the process guard (session_guard.py)"):
            with self.subTest(user=user):
                self.assertIn(user, doc)


if __name__ == "__main__":
    unittest.main()
