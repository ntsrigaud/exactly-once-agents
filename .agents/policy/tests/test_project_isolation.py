"""The template's policy tests judge the template's rules only (#1314).

`policy.evaluate` loads the project's own rules when no `project` is passed: `_evaluate` calls
`load_project_policy()`, whose default path is `.agents/policy/project_policy.py`. The template
has no such file, so a test that leaves `project` out passes here and fails in an installed
project whose rules deny more. `policy_isolation.py` points that default at a path that does
not exist while a test module runs (its `setUpModule`), and restores it when the module ends,
so a project's own test modules in the same run still load the project's rules. A test about
project rules passes `project=<module>` or gives `load_project_policy` a path: neither reads
the default, so both keep testing the real loader.

The check here reads every test file (`.agents/policy/tests/` and `tests/`; in an installed
project, the files the template manifest records) and names, as `file:line`, each place that
reaches `evaluate` with the default project in the test process without the isolation:

- a use of `evaluate` or `evaluate_in_time` that passes no `project`, also through `getattr`
  with the name as a literal; a decorator or default value counts as run at import (#1350),
- an import of an adapter that calls `evaluate`, also by name (`importlib.import_module`,
  `runpy.run_module`), or by path (`runpy.run_path`, `spec_from_file_location`), or an adapter
  script named in a module that runs scripts in process (`script_harness`),
- an import of a test module that itself needs the isolation.

A `self.evaluate` or `cls.evaluate` in a module that defines its own `evaluate` is that method,
not the policy's. An adapter started as a real process loads its own `policy` and the project
file beside it: the tests start it from `policy_isolation.policy_copy()`, and
`RealProcessAdapterTest` runs them under a planted project file (#1350 AC1).

Limits, not detected (#1350 AC2):
- `getattr` with a name that is not a literal, or any other dynamic lookup of `evaluate`,
- an adapter script named only through a table or constant in another module,
- an import of a test module from another directory than the importing module's,
- code a test writes as a string and runs.

Run: python3 -m unittest discover -s .agents/policy/tests -p 'test_project_isolation.py'
"""
import ast
import inspect
import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tiers import slow

TESTS_DIR = Path(__file__).resolve().parent
POLICY_DIR = TESTS_DIR.parent
REPO_ROOT = POLICY_DIR.parents[1]
sys.path.insert(0, str(POLICY_DIR))

import policy  # noqa: E402

HELPER = "policy_isolation"
ISOLATE = "isolate_project_policy"
FIXTURE = "setUpModule"
EVALUATORS = ("evaluate", "evaluate_in_time")
# `project` is this positional argument of evaluate (0-based), read from its signature.
PROJECT_POSITION = list(
    inspect.signature(getattr(policy, EVALUATORS[0])).parameters).index("project")
MANIFEST = REPO_ROOT / ".agents" / "template-manifest.json"

# A project file whose rules deny a make target the template allows, and every other command:
# any evaluation that loads it is a deny.
PLANTED = '''\
from policy import Rule

RULES = [
    Rule("deny", r"\\Amake\\s+test\\b", "The project runs its tests elsewhere.", "planted-make"),
    Rule("deny", r"", "The project denies every command.", "planted-all"),
]
'''
PLANTED_LINES = ("make test", "ls")

# The tests of #1314, which failed in an installed project.
NAMED = (
    "test_policy.MakeTargetsTest.test_other_targets_after_options_keep_their_decision",
    "test_policy.ExpandedGatedSubcommandTest.test_another_gated_program_is_asked_or_denied",
    "test_policy.ExpandedGatedSubcommandTest.test_a_literal_subcommand_keeps_its_decision",
)
# Left out of the run under a planted rule: the cost tests, about 90 of the 107 s of
# `test_policy.py`. They run under the same module fixture as the tests that do run, and the
# check below reads their calls like every other.
SLOW = (
    "test_policy.BraceCostTest.test_brace_work_is_linear_in_the_command",
    "test_policy.ChainCopyTest.test_a_chain_of_runners_copies_no_words",
    "test_policy.ChainCopyTest.test_a_long_chain_is_judged_as_a_short_one",
    "test_policy.RunnerChainTest.test_a_chain_of_runners_is_lexed_once",
    "test_policy.RunnerChainTest.test_a_long_chain_is_judged_as_a_short_one",
    "test_policy.UnwrapCostTest.test_a_long_prefix_hides_no_command",
    "test_policy.UnwrapCostTest.test_unwrapping_is_linear_in_the_leading_words",
    "test_policy.VerdictTest.test_same_line_script_matrix_is_unread_code",
)

# Runs tests in a child whose default project file is the planted one, as in a project that
# has a project_policy.py: `argv` as `python3 -m unittest` takes it, or every test of `module`
# but those in `without`. Prints what the planted file decides before and after the run.
DRIVER = '''\
import json
import sys
import unittest

spec = json.loads(sys.argv[1])
sys.path[:0] = [spec["tests"], spec["policy"]]
import policy

policy.load_project_policy.__defaults__ = (spec["planted"],)


def planted():
    return [policy.evaluate(line, {}, project=policy._DEFAULT).action for line in spec["lines"]]


def flat(suite):
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from flat(item)
        else:
            yield item


before, loaded = planted(), None
runner = unittest.TextTestRunner(stream=sys.stderr, verbosity=0)
if "argv" in spec:
    result = unittest.main(module=None, argv=["unittest"] + spec["argv"], exit=False,
                           testRunner=runner).result
else:
    tests = list(flat(unittest.defaultTestLoader.loadTestsFromName(spec["module"])))
    loaded = [test.id() for test in tests]
    result = runner.run(unittest.TestSuite(
        test for test in tests if test.id() not in spec["without"]))
print(json.dumps({"before": before, "after": planted(), "ran": result.testsRun,
                  "passed": result.wasSuccessful(), "loaded": loaded,
                  "skipped": [test.id() for test, _ in result.skipped]}))
'''


def run_planted(**spec):
    """Run DRIVER with `spec`; (its printed summary or None, the child's output)."""
    with tempfile.TemporaryDirectory() as tmp:
        planted = Path(tmp) / "project_policy.py"
        planted.write_text(PLANTED)
        spec.update(tests=str(TESTS_DIR), policy=str(POLICY_DIR), planted=str(planted),
                    lines=PLANTED_LINES)
        return run_driver(spec, REPO_ROOT)


def run_driver(spec, cwd):
    """Run DRIVER with the complete `spec` in `cwd`; (its summary or None, the output)."""
    child = subprocess.run([sys.executable, "-c", DRIVER, json.dumps(spec)], cwd=cwd,
                           capture_output=True, text=True, timeout=170, check=False)
    output = (child.stdout + child.stderr)[-4000:]
    try:
        return json.loads(child.stdout.strip().splitlines()[-1]), output
    except (IndexError, ValueError):
        return None, output


# ---- The check of AC2 ------------------------------------------------------------------------

def evaluating_adapters(policy_dir=POLICY_DIR):
    """The adapters that call evaluate: a test that runs one in process evaluates too."""
    return frozenset(path.stem for path in policy_dir.glob("adapter_*.py")
                     if re.search(r"\bpolicy\.evaluate", path.read_text(encoding="utf-8")))


def _passes_project(call):
    if any(keyword.arg == "project" for keyword in call.keywords):
        return True
    head = call.args[:PROJECT_POSITION + 1]
    return len(head) > PROJECT_POSITION and not any(isinstance(a, ast.Starred) for a in head)


_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)


def _nodes(node, deferred=False):
    """(node, whether it runs only when a function is called) for every node under `node`.
    A function's decorators and default values run where it is defined, its body when called."""
    for child in ast.iter_child_nodes(node):
        yield child, deferred
        if not isinstance(child, _FUNCTIONS):
            yield from _nodes(child, deferred)
            continue
        eager = [*getattr(child, "decorator_list", ()), *child.args.defaults,
                 *(value for value in child.args.kw_defaults if value is not None)]
        for part in eager:
            yield part, deferred
            yield from _nodes(part, deferred)
        skip = {id(part) for part in eager} | {id(child.args)}
        for part in [*ast.iter_child_nodes(child.args), *ast.iter_child_nodes(child)]:
            if id(part) not in skip:
                yield part, True
                yield from _nodes(part, True)


# Calls that load a module by its name, or a file by its path, into this process.
_LOAD_BY_NAME = ("import_module", "run_module", "__import__")
_LOAD_BY_PATH = ("run_path", "spec_from_file_location", "SourceFileLoader")


def _called_name(call):
    func = call.func
    return func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)


def _strings(nodes):
    return [node.value for root in nodes for node in ast.walk(root)
            if isinstance(node, ast.Constant) and isinstance(node.value, str)]


def _own_methods(tree):
    """The evaluator names the module defines itself, as a function or a method."""
    return {node.name for node in ast.walk(tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and node.name in EVALUATORS}


def _is_isolate(func):
    if isinstance(func, ast.Attribute):
        return (func.attr == ISOLATE and isinstance(func.value, ast.Name)
                and func.value.id == HELPER)
    return isinstance(func, ast.Name) and func.id == ISOLATE


def applies_isolation(tree):
    """Whether the module's setUpModule isolates the project policy: the helper's own, imported
    under that name, or a function whose body calls the helper outside any condition."""
    applies = False
    for statement in tree.body:
        if isinstance(statement, ast.ImportFrom):
            for alias in statement.names:
                if (alias.asname or alias.name) == FIXTURE:
                    applies = statement.module == HELPER and alias.name == FIXTURE
        elif isinstance(statement, ast.FunctionDef) and statement.name == FIXTURE:
            applies = any(isinstance(line, ast.Expr) and isinstance(line.value, ast.Call)
                          and _is_isolate(line.value.func) for line in statement.body)
        elif isinstance(statement, ast.Assign) and any(
                isinstance(target, ast.Name) and target.id == FIXTURE
                for target in statement.targets):
            applies = False
    return applies


def reaches(tree, adapters, siblings):
    """([(line, what, deferred)], {sibling module: line of its import}) for one module: where it
    reaches evaluate with the default project, and the sibling modules it imports."""
    found, imported, harness, named = [], {}, False, None
    with_project = {id(node.func) for node in ast.walk(tree)
                    if isinstance(node, ast.Call) and _passes_project(node)}
    bare = {alias.asname or alias.name
            for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)
            and node.module == "policy" for alias in node.names if alias.name in EVALUATORS}
    own = _own_methods(tree)
    for node, deferred in _nodes(tree):
        if isinstance(node, ast.Call):
            name = _called_name(node)
            if name == "getattr" and len(node.args) >= 2 and id(node) not in with_project:
                attribute = node.args[1]
                if isinstance(attribute, ast.Constant) and attribute.value in EVALUATORS:
                    found.append((node.lineno, f"uses {attribute.value} without project=",
                                  deferred))
            elif name in _LOAD_BY_NAME:
                module = next(iter(_strings(node.args[:1])), "").split(".")[0]
                if module in adapters:
                    found.append((node.lineno, f"imports {module}, which calls evaluate", True))
            elif name in _LOAD_BY_PATH:
                script = next((a for a in sorted(adapters)
                               for text in _strings(node.args) if f"{a}.py" in text), None)
                if script:
                    found.append((node.lineno, f"names {script}.py, which it loads in process "
                                               f"({name})", True))
            continue
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            if isinstance(node, ast.Import):
                modules = [alias.name.split(".")[0] for alias in node.names]
            else:
                modules = [(node.module or "").split(".")[0]]
            for module in modules:
                if module in adapters:
                    found.append((node.lineno, f"imports {module}, which calls evaluate", True))
                elif module == "script_harness":
                    harness = True
                elif module in siblings:
                    imported.setdefault(module, node.lineno)
        elif isinstance(node, ast.Attribute) and node.attr in EVALUATORS:
            mine = (node.attr in own and isinstance(node.value, ast.Name)
                    and node.value.id in ("self", "cls"))
            if id(node) not in with_project and not mine:
                found.append((node.lineno, f"uses {node.attr} without project=", deferred))
        elif isinstance(node, ast.Name) and node.id in bare and isinstance(node.ctx, ast.Load):
            if id(node) not in with_project:
                found.append((node.lineno, f"uses {node.id} without project=", deferred))
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and named is None:
            script = next((a for a in sorted(adapters) if f"{a}.py" in node.value), None)
            if script:
                named = (node.lineno, f"names {script}.py, which it can run in process "
                                      "(script_harness)", True)
    if harness and named:
        found.append(named)
    return sorted(found), imported


def offenders(sources, adapters):
    """`file:line: what` for each place in `sources` ({path: source}) that reaches evaluate
    with the default project and no isolation. A test module (`test*.py`) is isolated by its
    setUpModule, except for what runs at import; any other module has no fixture of its own."""
    facts = {}
    for path, source in sources.items():
        tree = ast.parse(source, filename=path)
        directory, _, name = path.rpartition("/")
        siblings = {other.rpartition("/")[2][:-3] for other in sources
                    if other.rpartition("/")[0] == directory and other != path}
        found, imported = reaches(tree, adapters, siblings)
        facts[path] = (name.startswith("test"), applies_isolation(tree), found,
                       {f"{directory}/{module}.py": line for module, line in imported.items()})
    needs = {path for path, (_, _, found, _) in facts.items() if found}
    grown = True
    while grown:  # a module that imports one that needs the isolation needs it too
        grown = False
        for path, (_, _, _, imported) in facts.items():
            if path not in needs and needs & set(imported):
                needs.add(path)
                grown = True
    problems = []
    for path in sorted(facts):
        is_test, applies, found, imported = facts[path]
        found = found + [(line, f"imports {other.rpartition('/')[2]}, which reaches evaluate",
                          True) for other, line in imported.items() if other in needs]
        for line, what, deferred in sorted(found):
            if not is_test:
                problems.append(f"{path}:{line}: {what}, in a module no fixture isolates")
            elif not deferred:
                problems.append(f"{path}:{line}: {what}, at import, before any fixture runs")
            elif not applies:
                problems.append(f"{path}:{line}: {what}, and no {FIXTURE} of the module calls "
                                f"{HELPER}.{ISOLATE}")
    return problems


def checked_sources(root=REPO_ROOT):
    """{path from the repository root: source} of the template's test files under `root`: all
    of them in the template repository, the ones the manifest records in an installed project."""
    tests = root / TESTS_DIR.relative_to(REPO_ROOT)
    manifest = root / MANIFEST.relative_to(REPO_ROOT)
    paths = sorted(tests.glob("*.py"))
    if (root / "tests").is_dir():
        paths += sorted((root / "tests").rglob("*.py"))
    names = {path.relative_to(root).as_posix(): path for path in paths}
    if manifest.is_file():
        shipped = set(json.loads(manifest.read_text(encoding="utf-8"))["files"])
        names = {name: path for name, path in names.items() if name in shipped}
    return {name: path.read_text(encoding="utf-8") for name, path in names.items()}


def module(body, hook=""):
    """The source of a test module: `hook` at module level, `body` inside one test."""
    lines = "".join(f"        {line}\n" for line in body.splitlines())
    return (f"import unittest\nimport policy\n{hook}\n\n"
            f"class T(unittest.TestCase):\n    def test_it(self):\n{lines}")


IMPORTED = f"from {HELPER} import {FIXTURE}\n"
CALLED = f"import {HELPER}\n\ndef {FIXTURE}():\n    {HELPER}.{ISOLATE}()\n"
ADAPTERS = frozenset({"adapter_claude"})


class UnisolatedEvaluationTest(unittest.TestCase):
    """AC2: a test that reaches evaluate without the isolation is named by file and line."""

    def found(self, sources):
        return offenders(sources, ADAPTERS)

    def test_no_template_test_reaches_evaluate_without_the_isolation(self):
        sources = checked_sources()
        for name in ("test_policy.py", "test_adapters.py", "test_project_isolation.py"):
            self.assertIn(f".agents/policy/tests/{name}", sources)
        found = offenders(sources, evaluating_adapters())
        self.assertEqual(found, [], "{} places reach policy.evaluate with the project's own "
                         "rules; pass project=, or isolate the module ({}):\n{}".format(
                             len(found), IMPORTED.strip(), "\n".join(found[:60])))

    def test_the_adapters_that_evaluate_are_read_from_the_policy_directory(self):
        adapters = evaluating_adapters()
        self.assertTrue(adapters)
        self.assertNotIn("adapter_claude_prompt", adapters)  # it adds context, judges nothing
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "adapter_new.py").write_text("policy.evaluate_in_time(command)\n")
            (Path(tmp) / "adapter_other.py").write_text("print('no evaluation')\n")
            (Path(tmp) / "policy.py").write_text("def evaluate(): policy.evaluate()\n")
            self.assertEqual(evaluating_adapters(Path(tmp)), {"adapter_new"})

    def test_an_evaluation_without_project_is_named_by_file_and_line(self):
        for call in ('policy.evaluate("ls", {})', 'policy.evaluate("ls", {}, agent="a")',
                     'policy.evaluate_in_time("ls", {})', 'policy.evaluate("ls", **options)',
                     'policy.evaluate(*arguments)', 'decide = policy.evaluate',
                     'map(policy.evaluate, lines)', 'self.policy.evaluate("ls")'):
            with self.subTest(call=call):
                found = self.found({"tests/test_x.py": module(call)})
                self.assertEqual(len(found), 1, found)
                self.assertTrue(found[0].startswith("tests/test_x.py:7: uses evaluate"), found)

    def test_a_bare_name_imported_from_the_policy_is_read_too(self):
        source = module('evaluate("ls", {})', "from policy import evaluate")
        self.assertEqual(len(self.found({"tests/test_x.py": source})), 1)
        local = module('evaluate = policy._evaluate\nevaluate("ls", {})')
        self.assertEqual(self.found({"tests/test_x.py": local}), [])

    def test_an_evaluation_that_passes_project_is_isolated_by_itself(self):
        for call in ('policy.evaluate("ls", {}, project=None)',
                     'policy.evaluate("ls", {}, (), None, None)',
                     'policy.evaluate("ls", project=policy._DEFAULT)',
                     'policy.evaluate_in_time("ls", {}, project=rules)'):
            with self.subTest(call=call):
                self.assertEqual(self.found({"tests/test_x.py": module(call)}), [])

    def test_a_module_whose_fixture_isolates_is_not_named(self):
        for hook in (IMPORTED, CALLED,
                     CALLED.replace(f"{HELPER}.{ISOLATE}", ISOLATE)
                     .replace(f"import {HELPER}", f"from {HELPER} import {ISOLATE}")):
            with self.subTest(hook=hook):
                source = module('policy.evaluate("ls", {})', hook)
                self.assertEqual(self.found({"tests/test_x.py": source}), [])

    def test_a_fixture_that_does_not_isolate_is_named(self):
        for hook in ("def setUpModule():\n    pass\n",
                     f"from {HELPER} import {ISOLATE}\n",
                     f"from other import {FIXTURE}\n",
                     IMPORTED + "def setUpModule():\n    pass\n",
                     IMPORTED + "setUpModule = None\n",
                     f"import {HELPER}\n\ndef setUpModule():\n    if rare:\n"
                     f"        {HELPER}.{ISOLATE}()\n"):
            with self.subTest(hook=hook):
                source = module('policy.evaluate("ls", {})', hook)
                found = self.found({"tests/test_x.py": source})
                self.assertEqual(len(found), 1, found)
                self.assertIn(f"no {FIXTURE} of the module calls {HELPER}.{ISOLATE}", found[0])

    def test_an_evaluation_at_import_is_named_even_in_an_isolated_module(self):
        source = IMPORTED + 'import policy\nALLOWED = policy.evaluate("ls", {}).action\n'
        self.assertEqual(self.found({"tests/test_x.py": source}),
                         ["tests/test_x.py:3: uses evaluate without project=, at import, "
                          "before any fixture runs"])

    def test_a_helper_module_must_pass_project(self):
        source = "import policy\n\ndef decide(line):\n    return policy.evaluate(line, {})\n"
        self.assertEqual(self.found({"tests/support.py": IMPORTED + source}),
                         ["tests/support.py:5: uses evaluate without project=, in a module no "
                          "fixture isolates"])

    def test_an_adapter_run_in_process_is_named(self):
        imported = module("import adapter_claude\nadapter_claude.main()")
        found = self.found({"tests/test_x.py": imported})
        self.assertEqual(len(found), 1, found)
        self.assertTrue(found[0].startswith("tests/test_x.py:7: imports adapter_claude"), found)
        harness = module('run_script(DIR / "adapter_claude.py")',
                         "from script_harness import run_script")
        found = self.found({"tests/test_x.py": harness})
        self.assertEqual(len(found), 1, found)
        self.assertTrue(found[0].startswith("tests/test_x.py:7: names adapter_claude.py"), found)
        for source in (module('subprocess.run([DIR / "adapter_claude.py"])'),
                       module('run_script(DIR / "pr_wait.py")',
                              "from script_harness import run_script"),
                       module("import adapter_claude", IMPORTED)):
            with self.subTest(source=source):
                self.assertEqual(self.found({"tests/test_x.py": source}), [])

    def test_an_evaluation_reached_through_getattr_is_named(self):
        # #1350 AC2: getattr with the evaluator's name as a literal.
        for call in ('getattr(policy, "evaluate")("ls", {})',
                     'decide = getattr(policy, "evaluate_in_time")'):
            with self.subTest(call=call):
                found = self.found({"tests/test_x.py": module(call)})
                self.assertEqual(len(found), 1, found)
                self.assertTrue(found[0].startswith("tests/test_x.py:7: uses evaluate"), found)
        for call in ('getattr(policy, "evaluate")("ls", {}, project=None)',
                     'getattr(policy, "PROJECT_POLICY_FILE")', 'getattr(self, "name")'):
            with self.subTest(call=call):
                self.assertEqual(self.found({"tests/test_x.py": module(call)}), [])

    def test_a_default_or_decorator_evaluated_at_import_is_named(self):
        # #1350 AC2: a default argument and a decorator run when the def runs, at import.
        at_import = "uses evaluate without project=, at import, before any fixture runs"
        for hook in ('def helper(decision=policy.evaluate("ls", {})):\n    return decision\n',
                     '@remember(policy.evaluate("ls", {}))\ndef helper():\n    pass\n',
                     'def helper(*, decision=policy.evaluate("ls", {})):\n    pass\n',
                     'helper = lambda decision=policy.evaluate("ls", {}): decision\n'):
            with self.subTest(hook=hook):
                found = self.found({"tests/test_x.py": module("pass", IMPORTED + hook)})
                self.assertEqual(found, [f"tests/test_x.py:4: {at_import}"])
        # A def inside a function runs when that function is called: its default is deferred.
        nested = module('def helper(decision=policy.evaluate("ls", {})):\n    pass', IMPORTED)
        self.assertEqual(self.found({"tests/test_x.py": nested}), [])

    def test_an_adapter_loaded_with_runpy_or_importlib_is_named(self):
        # #1350 AC2: an adapter run in process without script_harness.
        for hook, call, what in (
                ("import runpy", 'runpy.run_path(str(DIR / "adapter_claude.py"))',
                 "names adapter_claude.py"),
                ("import runpy", 'runpy.run_module("adapter_claude", run_name="__main__")',
                 "imports adapter_claude"),
                ("import importlib", 'importlib.import_module("adapter_claude")',
                 "imports adapter_claude"),
                ("from importlib import import_module", 'import_module("adapter_claude")',
                 "imports adapter_claude"),
                ("import importlib.util",
                 'importlib.util.spec_from_file_location("a", DIR / "adapter_claude.py")',
                 "names adapter_claude.py")):
            with self.subTest(call=call):
                found = self.found({"tests/test_x.py": module(call, hook)})
                self.assertEqual(len(found), 1, found)
                self.assertTrue(found[0].startswith(f"tests/test_x.py:7: {what}"), found)
        for hook, call in (("import runpy", 'runpy.run_path(str(DIR / "pr_wait.py"))'),
                           ("import importlib", 'importlib.import_module("pr_wait")'),
                           ("import runpy", 'subprocess.run([DIR / "adapter_claude.py"])')):
            with self.subTest(call=call):
                self.assertEqual(self.found({"tests/test_x.py": module(call, hook)}), [])

    def test_a_modules_own_evaluate_method_is_not_named(self):
        # #1350 AC3: `self.evaluate` in a module that defines its own `evaluate`.
        own = ("import unittest\n\n\nclass T(unittest.TestCase):\n"
               "    def evaluate(self, line):\n        return line\n\n"
               "    def test_it(self):\n        self.evaluate('ls')\n"
               "        check = self.evaluate\n")
        self.assertEqual(self.found({"tests/test_x.py": own}), [])
        # Without a def of that name, `self.evaluate` may be the policy's: still named.
        found = self.found({"tests/test_x.py": module("self.evaluate('ls')")})
        self.assertEqual(len(found), 1, found)
        # The policy's evaluate reached through an attribute of self stays named.
        found = self.found({"tests/test_x.py": own + "        self.policy.evaluate('ls')\n"})
        self.assertEqual(len(found), 1, found)
        self.assertTrue(found[0].startswith("tests/test_x.py:11: uses evaluate"), found)

    def test_an_installed_project_reads_only_the_files_its_manifest_lists(self):
        # #1350 AC4: in an installed project the template manifest names the template's files.
        names = (".agents/policy/tests/test_a.py", ".agents/policy/tests/test_mine.py",
                 "tests/test_c.py", "tests/unit/test_d.py")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in names:
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).write_text(f"# {name}\n")
            self.assertEqual(checked_sources(root), {name: f"# {name}\n" for name in names})
            manifest = {name: "0" * 64 for name in (names[0], names[3], ".agents/config.json")}
            (root / ".agents" / "template-manifest.json").write_text(
                json.dumps({"files": manifest}))
            self.assertEqual(checked_sources(root),
                             {name: f"# {name}\n" for name in (names[0], names[3])})

    def test_a_module_that_imports_one_that_needs_the_isolation_needs_it_too(self):
        sources = {"tests/test_a.py": module('policy.evaluate("ls", {})', IMPORTED),
                   "tests/test_b.py": module("from test_a import T as Other"),
                   "tests/test_c.py": module("import test_b"),
                   "other/test_d.py": module("import test_a")}
        self.assertEqual(self.found(sources), [
            "tests/test_b.py:7: imports test_a.py, which reaches evaluate, and no setUpModule "
            "of the module calls policy_isolation.isolate_project_policy",
            "tests/test_c.py:7: imports test_b.py, which reaches evaluate, and no setUpModule "
            "of the module calls policy_isolation.isolate_project_policy"])
        sources["tests/test_a.py"] = module('policy.evaluate("ls", {}, project=None)')
        self.assertEqual(self.found(sources), [])


# Each test runs policy tests again in a child process: the slow tier (#1617).
@slow
class PlantedProjectPolicyTest(unittest.TestCase):
    """AC1: the policy tests pass where the project's own rules deny more."""

    def test_the_policy_tests_pass_under_a_project_rule(self):
        summary, output = run_planted(module="test_policy", without=SLOW)
        self.assertIsNotNone(summary, output)
        self.assertEqual(summary["before"], ["deny", "deny"], "the planted file is not loaded")
        for name in NAMED + SLOW:
            self.assertIn(name, summary["loaded"])
        self.assertFalse(set(NAMED) & set(SLOW))
        self.assertTrue(summary["passed"], output)
        self.assertEqual(summary["ran"], len(summary["loaded"]) - len(SLOW))
        self.assertGreater(summary["ran"], 500)
        self.assertEqual(summary["after"], ["deny", "deny"],
                         "the project's file is not the default again after the module")

    def test_each_way_of_running_a_test_is_isolated(self):
        selected = [arg for name in NAMED for arg in ("-k", name.partition(".")[2])]
        ways = {
            "a part": ["discover", "-s", str(TESTS_DIR), "-p", "test_policy.py"] + selected,
            "a module": ["test_policy"] + selected,
            "a test": list(NAMED),
        }
        for way, argv in ways.items():
            with self.subTest(way=way):
                summary, output = run_planted(argv=argv)
                self.assertIsNotNone(summary, output)
                self.assertEqual(summary["before"], ["deny", "deny"])
                self.assertTrue(summary["passed"], output)
                self.assertEqual(summary["ran"], len(NAMED), output)

    def test_a_project_file_beside_the_policy_is_what_the_isolation_hides(self):
        # A copy of the policy with a real project_policy.py at its default path: planting the
        # loader's default, as the tests above do, stands for this file.
        script = ("import sys; sys.path[:0] = sys.argv[1:3]; import policy, policy_isolation\n"
                  "def decide():\n"
                  "    return policy.evaluate('make test', {}, project=policy._DEFAULT).action\n"
                  "seen = [decide()]\n"
                  "policy_isolation.isolate_project_policy()\n"
                  "given = policy.load_project_policy(policy.PROJECT_POLICY_FILE)\n"
                  "seen += [decide(), policy.evaluate('make test', {}).action,\n"
                  "         type(given).__name__]\n"
                  "policy_isolation.restore_project_policy()\n"
                  "print(*seen, decide())\n")
        with tempfile.TemporaryDirectory() as tmp:
            copy = Path(tmp) / "policy"
            (copy / "tests").mkdir(parents=True)
            shutil.copy(POLICY_DIR / "policy.py", copy / "policy.py")
            shutil.copy(TESTS_DIR / f"{HELPER}.py", copy / "tests" / f"{HELPER}.py")
            (copy / "project_policy.py").write_text(PLANTED)
            child = subprocess.run(
                [sys.executable, "-c", script, str(copy), str(copy / "tests")], cwd=tmp,
                capture_output=True, text=True, timeout=60, check=False)
        self.assertEqual(child.stdout.split(), ["deny", "allow", "allow", "module", "deny"],
                         child.stdout + child.stderr)

    def test_the_default_loader_is_the_only_way_to_the_project_file(self):
        # What the isolation replaces: the one default of load_project_policy, which evaluate
        # reaches through a single call without arguments.
        self.assertEqual(list(inspect.signature(policy.load_project_policy).parameters),
                         ["path"])
        self.assertEqual(policy.load_project_policy.__defaults__, (policy.PROJECT_POLICY_FILE,))
        tree = ast.parse((POLICY_DIR / "policy.py").read_text(encoding="utf-8"))
        calls = [node for node in ast.walk(tree) if isinstance(node, ast.Call)
                 and isinstance(node.func, ast.Name) and node.func.id == "load_project_policy"]
        self.assertEqual([(len(call.args), len(call.keywords)) for call in calls], [(0, 0)])
        self.assertNotIn("PROJECT_POLICY_FILE", {
            node.id for node in ast.walk(tree)
            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load)
            and node.lineno != policy.load_project_policy.__code__.co_firstlineno})


# ---- AC1 of #1350: the adapters the tests start as real processes ----------------------------

# The test modules that start an adapter as a real process.
REAL_PROCESS_MODULES = ("test_adapters", "test_adapter_agy", "test_adapter_grok",
                        "test_adapter_neo")
# A project file beside the policy that exempts every rule a project may exempt, so
# `docker compose down` is allowed, and denies `git status`, which the template allows.
EXEMPTING = '''\
from policy import Rule

RULES = [Rule("deny", r"\\Agit\\s+status\\b", "The project denies git status.", "planted")]


def exempt(rule_id, segment, config):
    return True
'''
EXEMPTING_LINES = ("docker compose down", "git status")
# What the real-process tests read beside the policy directory, from the repository root.
ROOT_FILES = (".agents/config.json", ".agents/hooks.json", ".neo/config.toml",
              ".grok/hooks/policy.json", ".claude/settings.json", "scripts/install.sh",
              "scripts/install_migrations.json")
# One test of each way a module starts an adapter, which the selection must find.
KNOWN_REAL_PROCESS = (
    "test_adapters.ClaudeAdapterTest.test_deny_exits_2_with_reason_on_stderr",
    "test_adapters.ClaudeAdapterUnderGrokTest.test_a_grok_call_steps_aside_in_a_real_interpreter",
    "test_adapters.AgyHookWiringTest.test_command_resolves_from_repo_root_and_agents_dir",
    "test_adapter_grok.GrokAdapterTest.test_a_real_process_answers_by_the_contract",
    "test_adapter_grok.GrokRecordsTest.test_a_fifo_at_the_records_path_does_not_delay_the_answer",
    "test_adapter_neo.NeoAdapterTest.test_a_real_process_answers_by_the_contract",
    "test_adapter_neo.NeoProjectHookFileTest.test_the_hook_command_runs_from_the_workspace",
)


def _starts_a_process(call):
    """Whether `call` runs a script as a real process: `in_process=False`, or `subprocess.run`
    of a list that starts with the interpreter or a shell. A run of a module (`-m`), such as a
    test module run again in a child, is none: the tests it runs are selected themselves."""
    if any(keyword.arg == "in_process" and isinstance(keyword.value, ast.Constant)
           and keyword.value.value is False for keyword in call.keywords):
        return True
    func, args = call.func, call.args
    if not (isinstance(func, ast.Attribute) and func.attr == "run"
            and isinstance(func.value, ast.Name) and func.value.id == "subprocess"
            and args and isinstance(args[0], ast.List) and args[0].elts):
        return False
    words = [ast.unparse(word) for word in args[0].elts[:2]]
    return words[0] in ("sys.executable", "'sh'", "'bash'") and words[1:] != ["'-m'"]


def real_process_tests(source, module):
    """The ids of the tests in `source` (module `module`) that start a real process, directly
    or through a method of their class that does."""
    ids = []
    for cls in ast.parse(source).body:
        if not isinstance(cls, ast.ClassDef):
            continue
        calls = {method.name: [node for node in ast.walk(method) if isinstance(node, ast.Call)]
                 for method in cls.body if isinstance(method, ast.FunctionDef)}
        marked = {name for name, found in calls.items() if any(map(_starts_a_process, found))}
        grown = True
        while grown:
            reached = {name for name, found in calls.items() if name not in marked and any(
                isinstance(call.func, ast.Attribute) and isinstance(call.func.value, ast.Name)
                and call.func.value.id == "self" and call.func.attr in marked
                for call in found)}
            marked |= reached
            grown = bool(reached)
        ids += [f"{module}.{cls.name}.{name}" for name in calls
                if name.startswith("test") and name in marked]
    return ids


def all_real_process_tests():
    return [test for module in REAL_PROCESS_MODULES for test in real_process_tests(
        (TESTS_DIR / f"{module}.py").read_text(encoding="utf-8"), module)]


class RealProcessAdapterTest(unittest.TestCase):
    """AC1 of #1350: the adapter tests that start real processes judge the template's rules,
    also where a project file beside the policy exempts `docker compose down`."""

    def test_the_real_process_tests_are_selected(self):
        tests = all_real_process_tests()
        self.assertEqual(len(tests), len(set(tests)))
        for name in KNOWN_REAL_PROCESS:
            self.assertIn(name, tests)
        self.assertNotIn("test_adapters.ClaudeAdapterTest.test_ask_emits_permission_decision",
                         tests)

    def test_a_call_that_starts_a_process_is_told_from_one_that_does_not(self):
        source = ("class T:\n"
                  "    def helper(self):\n        subprocess.run([sys.executable, 'a.py'])\n"
                  "    def test_helper(self):\n        self.helper()\n"
                  "    def test_flag(self):\n        run(stdin, in_process=False)\n"
                  "    def test_shell(self):\n        subprocess.run(['sh', '-c', c])\n"
                  "    def test_in_process(self):\n        run(stdin, in_process=True)\n"
                  "    def test_git(self):\n        subprocess.run(['git', 'init'])\n"
                  "    def test_module(self):\n"
                  "        subprocess.run([sys.executable, '-m', 'unittest', 'm'])\n")
        self.assertEqual(real_process_tests(source, "m"),
                         ["m.T.test_helper", "m.T.test_flag", "m.T.test_shell"])

    # It runs the real-process adapter tests in a child process: the slow tier (#1617).
    @slow
    def test_the_real_process_tests_pass_under_an_exempting_project_file(self):
        tests = all_real_process_tests()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            copy = root / ".agents" / "policy"
            shutil.copytree(POLICY_DIR, copy, ignore=shutil.ignore_patterns(
                "__pycache__", "project_policy.py"))
            for name in ROOT_FILES:
                if (REPO_ROOT / name).is_file():
                    (root / name).parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy(REPO_ROOT / name, root / name)
            subprocess.run(["git", "init", "-q", str(root)], check=True, capture_output=True,
                           timeout=30)
            planted = copy / "project_policy.py"  # only ever in this copy
            planted.write_text(EXEMPTING)
            summary, output = run_driver({"tests": str(copy / "tests"), "policy": str(copy),
                                          "planted": str(planted), "lines": EXEMPTING_LINES,
                                          "argv": tests}, root)
        self.assertIsNotNone(summary, output)
        self.assertEqual(summary["before"], ["allow", "deny"], "the planted file is not loaded")
        self.assertEqual(summary["ran"], len(tests), output)
        self.assertTrue(summary["passed"], output)
        # A test may skip where its host or project lacks something (/proc, a runtime); the
        # Claude and Antigravity ones run everywhere.
        always = {name for name in KNOWN_REAL_PROCESS if name.startswith("test_adapters.")}
        self.assertFalse(always & set(summary["skipped"]), summary["skipped"])


if __name__ == "__main__":
    unittest.main()
