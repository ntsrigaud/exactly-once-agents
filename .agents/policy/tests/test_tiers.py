"""Tests for tiers.py, the slow test tier, and the workflows that choose it (#1617).

The slow tier holds the meta-tests that re-run other suites in subprocesses or measure how a
cost scales. They skip unless the environment sets `TEST_TIER=slow`, which CI sets nightly, on
a push to `dev` or `main`, and when a change touches a slow-tier path: `.agents/policy/`, the
workflows, the runner, or a script a slow test runs end to end (SLOW_TIER_PATHS below).

Run: python3 -m unittest discover -s .agents/policy/tests -p 'test_tiers.py' -v
"""
import ast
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
from unittest import mock

import tiers

REASON = "slow tier: set TEST_TIER=slow"
TESTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = TESTS_DIR.parents[2]
RUN_TESTS = REPO_ROOT / "scripts" / "run_tests.py"
WORKFLOWS = REPO_ROOT / ".github" / "workflows"
CI = WORKFLOWS / "ci.yml"
TEMPLATE_CI = WORKFLOWS / "template-ci.yml"
NIGHTLY = WORKFLOWS / "template-nightly.yml"
CI_RUNS_ON = "runs-on: ${{ fromJSON(vars.CI_RUNS_ON || '\"ubuntu-latest\"') }}"
TIER_STEP = "Choose the Test Tier"
ZERO = "0" * 40

# The slow tier (AC2): the tests that re-run other suites in subprocesses, launch roles as real
# processes, or measure how a cost scales. A class name stands for each of its tests.
# Each maps to the code it runs end to end, the paths whose change must run it on a pull
# request (AC5): the policy, plus the script it starts as a process. A test that only imports or
# reads a file beside it leaves that file to the fast tier, which runs the same module directly.
POLICY = ".agents/policy/"
SLOW_COVERS = {
    "test_records_isolation.RecordsIsolationTest"
    ".test_no_adapter_test_module_writes_the_real_records_file": (POLICY,),
    "test_project_isolation.PlantedProjectPolicyTest": (POLICY,),
    "test_project_isolation.RealProcessAdapterTest"
    ".test_the_real_process_tests_pass_under_an_exempting_project_file": (POLICY,),
    "test_agent_launch.PortabilityTest": (POLICY, "scripts/agent_launch.py"),
    "test_agent_launch.LauncherProcessTest": (POLICY, "scripts/agent_launch.py"),
    "test_agent_launch.AgyLauncherProcessTest": (POLICY, "scripts/agent_launch.py"),
    "test_agent_launch.NoProcLauncherProcessTest": (POLICY, "scripts/agent_launch.py"),
    "test_agent_launch.GrokLauncherProcessTest": (POLICY, "scripts/agent_launch.py"),
    "test_review_base.BaseRunTest": (POLICY, "scripts/review_base.py"),
    # Each re-runs its module's tests of the script, which start it as a process (#1615).
    "test_agents_clean.MacOSRunnerTest": (POLICY, "scripts/agents_clean.py"),
    "test_rebase_ticket.LaunchedEnvironmentTest": (POLICY, "scripts/rebase_ticket.py"),
    "test_policy.BraceCostTest": (POLICY,),
    "test_policy.SubscriptCostTest": (POLICY,),
    "test_policy.UnwrapCostTest": (POLICY,),
    "test_split_constructs.ConstructCostTest": (POLICY,),
    "test_split_constructs.ConstructCostSelfCheckTest": (POLICY,),
    # Re-runs other suites in a fixture project's child interpreters (#1618).
    "test_installed_values.InstalledValuesTest": (POLICY,),
}
SLOW_TESTS = tuple(SLOW_COVERS)
# What the tier itself rests on: the workflows that choose and run it, and the runner that
# reports a skipped test as skipped.
TIER_PATHS = (".github/workflows/", "scripts/run_tests.py")
# The one list (AC5): the step's SLOW_TIER_PATHS in ci.yml and template-ci.yml, which
# test_both_workflows_run_the_same_step keeps equal, must name exactly these paths.
SLOW_TIER_PATHS = tuple(sorted(set(TIER_PATHS).union(*SLOW_COVERS.values())))

# Loads the named tests in a child process under its own TEST_TIER. `run` runs them and prints
# each test's skip reason (None for a test that was not skipped); `inspect` runs nothing and
# prints the reason each test carries from a skip decorator.
DRIVER = textwrap.dedent('''\
    import json, sys, unittest

    def flat(suite):
        for item in suite:
            if isinstance(item, unittest.TestSuite):
                yield from flat(item)
            else:
                yield item

    mode, names = sys.argv[1], sys.argv[2:]
    tests = list(flat(unittest.defaultTestLoader.loadTestsFromNames(names)))
    reasons = {}
    if mode == "run":
        result = unittest.TestResult()
        unittest.TestSuite(tests).run(result)
        skipped = {test.id(): why for test, why in result.skipped}
        reasons = {test.id(): skipped.get(test.id()) for test in tests}
        problems = len(result.failures) + len(result.errors)
    else:
        for test in tests:
            method = getattr(test, test._testMethodName)
            marked = [item for item in (method, type(test))
                      if getattr(item, "__unittest_skip__", False)]
            reasons[test.id()] = marked[0].__unittest_skip_why__ if marked else None
        problems = 0
    print(json.dumps({"reasons": reasons, "problems": problems}))
''')


def run_case(tier, on_method, body=None):
    """Decorate a one-test case with `tiers.slow` under the TEST_TIER `tier` (None: unset) and
    run it; (the result, whether the test body ran)."""
    ran = []

    def test_it(self):
        ran.append(True)
        if body is not None:
            body(self)

    with mock.patch.dict(os.environ):
        os.environ.pop("TEST_TIER", None)
        if tier is not None:
            os.environ["TEST_TIER"] = tier
        if on_method:
            case = type("Case", (unittest.TestCase,), {"test_it": tiers.slow(test_it)})
        else:
            case = tiers.slow(type("Case", (unittest.TestCase,), {"test_it": test_it}))
    result = unittest.TestResult()
    case("test_it").run(result)
    return result, bool(ran)


class SlowDecoratorTest(unittest.TestCase):
    """AC1: `slow` skips a class or a method, naming the tier, unless TEST_TIER=slow."""

    def test_the_reason_names_the_variable(self):
        self.assertEqual(tiers.REASON, REASON)

    def test_without_the_slow_tier_a_class_or_method_skips_with_the_reason(self):
        for tier in (None, "", "fast", "SLOW", " slow"):
            for on_method in (False, True):
                with self.subTest(tier=tier, on_method=on_method):
                    result, ran = run_case(tier, on_method)
                    self.assertFalse(ran)
                    self.assertEqual([why for _, why in result.skipped], [REASON])
                    self.assertEqual((result.testsRun, result.failures, result.errors),
                                     (1, [], []))

    def test_in_the_slow_tier_a_class_or_method_runs(self):
        for on_method in (False, True):
            with self.subTest(on_method=on_method):
                result, ran = run_case("slow", on_method)
                self.assertTrue(ran)
                self.assertEqual((result.testsRun, result.skipped), (1, []))
                self.assertTrue(result.wasSuccessful())

    def test_in_the_slow_tier_a_failing_test_still_fails(self):
        for on_method in (False, True):
            with self.subTest(on_method=on_method):
                result, ran = run_case("slow", on_method, body=lambda case: case.fail("no"))
                self.assertTrue(ran)
                self.assertEqual((len(result.failures), result.skipped), (1, []))


def tier_env(tier):
    env = {key: value for key, value in os.environ.items() if key != "TEST_TIER"}
    if tier is not None:
        env["TEST_TIER"] = tier
    env["PYTHONPATH"] = os.pathsep.join(filter(None, [str(TESTS_DIR), env.get("PYTHONPATH")]))
    return env


def drive(mode, tier):
    """The skip reason of each slow test, from DRIVER in `mode` under the TEST_TIER `tier`."""
    child = subprocess.run([sys.executable, "-c", DRIVER, mode, *SLOW_TESTS], cwd=TESTS_DIR,
                           env=tier_env(tier), capture_output=True, text=True, timeout=120,
                           check=False)
    try:
        summary = json.loads(child.stdout.strip().splitlines()[-1])
    except (IndexError, ValueError):
        raise AssertionError(f"the driver printed no summary:\n{child.stderr[-4000:]}")
    return summary


class SlowTestsTest(unittest.TestCase):
    """AC2: the tests the ticket names carry the decorator, and a run without TEST_TIER reports
    them as skipped, never as passed."""

    def test_the_named_modules_are_covered(self):
        self.assertEqual({name.split(".")[0] for name in SLOW_TESTS},
                         {"test_records_isolation", "test_project_isolation",
                          "test_agent_launch", "test_review_base", "test_policy",
                          "test_split_constructs", "test_agents_clean", "test_rebase_ticket",
                          "test_installed_values"})

    def test_without_the_slow_tier_every_slow_test_is_reported_skipped(self):
        summary = drive("run", None)
        self.assertEqual(summary["problems"], 0, summary)
        reasons = summary["reasons"]
        self.assertGreaterEqual(len(reasons), len(SLOW_TESTS))
        for name in SLOW_TESTS:
            with self.subTest(name=name):
                mine = {test: why for test, why in reasons.items()
                        if test == name or test.startswith(name + ".")}
                self.assertTrue(mine, f"{name} loaded no test")
                self.assertEqual(set(mine.values()), {REASON}, mine)

    def test_in_the_slow_tier_no_slow_test_carries_the_tier_skip(self):
        reasons = drive("inspect", "slow")["reasons"]
        self.assertGreaterEqual(len(reasons), len(SLOW_TESTS))
        self.assertEqual({test for test, why in reasons.items() if why == REASON}, set())


SCRIPT_STRING = re.compile(r"scripts/[\w.-]+\.(?:py|sh)")


def is_slow(node):
    return any((isinstance(item, ast.Name) and item.id == "slow")
               or (isinstance(item, ast.Attribute) and item.attr == "slow")
               for item in node.decorator_list)


def script_joins(node):
    """The scripts a path join under `node` names: `<anything> / "scripts" / "<name>.py"`."""
    found = set()
    for each in ast.walk(node):
        if (isinstance(each, ast.BinOp) and isinstance(each.op, ast.Div)
                and isinstance(each.left, ast.BinOp) and isinstance(each.left.op, ast.Div)
                and isinstance(each.left.right, ast.Constant) and each.left.right.value == "scripts"
                and isinstance(each.right, ast.Constant) and isinstance(each.right.value, str)
                and each.right.value.endswith((".py", ".sh"))):
            found.add(f"scripts/{each.right.value}")
    return found


def script_strings(node):
    """The scripts a bare string under `node` names: exactly `scripts/<name>.py`."""
    return {each.value for each in ast.walk(node) if isinstance(each, ast.Constant)
            and isinstance(each.value, str) and SCRIPT_STRING.fullmatch(each.value)}


def slow_scripts(source, module):
    """{slow test id: the scripts it names} for the items `source` marks `@slow`: a class is
    `module.Class`, a method `module.Class.method`. A test names a script by a path join or a
    bare `scripts/<name>` string in its own body or in a class of the module it builds on, or
    through a path join assigned at the top of the module (`LAUNCHER = ROOT / "scripts" / ...`).
    """
    tree = ast.parse(source)
    classes = {node.name: node for node in tree.body if isinstance(node, ast.ClassDef)}
    constants = set()
    for node in tree.body:
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            constants |= script_joins(node)

    def lineage(cls, seen):
        if cls.name in seen:
            return
        seen.add(cls.name)
        yield cls
        for base in cls.bases:
            if isinstance(base, ast.Name) and base.id in classes:
                yield from lineage(classes[base.id], seen)

    found = {}
    for cls in classes.values():
        items = [(f"{module}.{cls.name}", cls)] if is_slow(cls) else []
        items += [(f"{module}.{cls.name}.{item.name}", item) for item in cls.body
                  if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and is_slow(item)]
        for name, item in items:
            scope = [item] + [base for base in lineage(cls, set()) if base is not cls]
            names = set(constants)
            for node in scope:
                names |= script_joins(node) | script_strings(node)
            found[name] = names
    return found


def suite_slow_scripts():
    found = {}
    for path in sorted(TESTS_DIR.glob("test_*.py")):
        found.update(slow_scripts(path.read_text(encoding="utf-8"), path.stem))
    return found


class SlowTierPathsTest(unittest.TestCase):
    """AC5: each slow test maps to the code it runs end to end, and every mapped path is a
    slow-tier path, so a change to that code runs the test on its pull request."""

    def test_every_slow_test_of_the_suite_is_mapped(self):
        self.assertEqual(set(suite_slow_scripts()), set(SLOW_COVERS))

    def test_every_script_a_slow_test_names_is_in_its_mapping(self):
        for name, scripts in suite_slow_scripts().items():
            with self.subTest(test=name):
                self.assertLessEqual(scripts, set(SLOW_COVERS.get(name, ())))

    def test_the_mapping_names_the_scripts_the_maintainer_listed(self):
        self.assertIn("scripts/agent_launch.py", SLOW_COVERS["test_agent_launch.PortabilityTest"])
        self.assertIn("scripts/review_base.py", SLOW_COVERS["test_review_base.BaseRunTest"])
        for path in (POLICY, ".github/workflows/", "scripts/agent_launch.py",
                     "scripts/review_base.py", "scripts/run_tests.py"):
            self.assertIn(path, SLOW_TIER_PATHS)

    def test_every_mapped_path_exists(self):
        # The installer ships each of them, so a fresh install holds them too.
        for path in SLOW_TIER_PATHS:
            with self.subTest(path=path):
                self.assertTrue((REPO_ROOT / path).exists(), path)

    def test_a_new_slow_test_or_an_unmapped_script_is_caught(self):
        source = textwrap.dedent('''\
            ROOT = None
            TOOL = ROOT / "scripts" / "tool.py"
            NOTE = "scripts/read_only.py"

            class Harness:
                def run(self):
                    return [ROOT / "scripts" / "helper.sh", "scripts/other.py"]

            @slow
            class NewTest(Harness):
                pass

            class Mixed:
                @tiers.slow
                def test_a(self):
                    return "python3 scripts/not_bare.py"

                def test_b(self):
                    return ROOT / "scripts" / "fast_only.py"
        ''')
        self.assertEqual(slow_scripts(source, "m"), {
            "m.NewTest": {"scripts/tool.py", "scripts/helper.sh", "scripts/other.py"},
            "m.Mixed.test_a": {"scripts/tool.py"}})


@unittest.skipIf(not RUN_TESTS.is_file(), "project has no scripts/run_tests.py")
class RunnerReportTest(unittest.TestCase):
    """AC2: the parallel runner reports a module whose every test is slow as `skipped`, never
    `ok`, outside the slow tier."""

    def run_runner(self, tier):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            shutil.copy(TESTS_DIR / "tiers.py", directory / "tiers.py")
            (directory / "test_only_slow.py").write_text(textwrap.dedent('''\
                import unittest
                from tiers import slow


                @slow
                class A(unittest.TestCase):
                    def test_a(self):
                        pass


                class B(unittest.TestCase):
                    @slow
                    def test_b(self):
                        pass
                '''))
            return subprocess.run([sys.executable, str(RUN_TESTS), "-s", str(directory),
                                   "-j", "1", "--timeout", "60"], cwd=tmp, env=tier_env(tier),
                                  capture_output=True, text=True, timeout=120, check=False)

    def test_outside_the_slow_tier_the_module_is_skipped(self):
        run = self.run_runner(None)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertRegex(run.stdout, r"(?m)^  skipped +[\d.]+s +2 tests  test_only_slow\.py"
                                     r"  \(2 skipped: slow tier: set TEST_TIER=slow\)$")
        self.assertIn("; 1 skipped\n", run.stdout)

    def test_in_the_slow_tier_the_module_runs(self):
        run = self.run_runner("slow")
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertRegex(run.stdout, r"(?m)^  ok +[\d.]+s +2 tests  test_only_slow\.py$")


def job_text(path, job):
    """The lines of the job `job` in the workflow at `path`, up to the next job."""
    lines = path.read_text(encoding="utf-8").splitlines()
    start = lines.index(f"  {job}:")
    end = next((i for i in range(start + 1, len(lines))
                if lines[i].startswith("  ") and not lines[i].startswith("   ")
                and lines[i].strip() and not lines[i].lstrip().startswith("#")), len(lines))
    return "\n".join(lines[start:end]) + "\n"


def step_text(job, name):
    """The text of the step `name` in a job's text, up to the next line indented no deeper than
    its dash (the next step, or the comment above it)."""
    lines = []
    for line in job.split(f"      - name: {name}\n", 1)[1].splitlines():
        if line.strip() and len(line) - len(line.lstrip()) <= 6:
            break
        lines.append(line)
    return "\n".join(lines).rstrip() + "\n"


def step_names(job):
    return [line.split("- name: ", 1)[1] for line in job.splitlines()
            if line.startswith("      - name: ")]


def step_paths(step):
    """The paths of the one `SLOW_TIER_PATHS:` line in a step's env, in order."""
    lines = [line.strip() for line in step.splitlines()
             if line.strip().startswith("SLOW_TIER_PATHS:")]
    if len(lines) != 1:
        raise AssertionError(f"expected one SLOW_TIER_PATHS line in the step:\n{step}")
    return tuple(lines[0].split(":", 1)[1].split())


def run_script(step):
    """The `run: |` block of a step's text, without its indentation."""
    body = step.split("        run: |\n", 1)[1]
    return textwrap.dedent(body)


@unittest.skipUnless(CI.exists() and TEMPLATE_CI.exists(), "project has no template workflows")
@unittest.skipIf(shutil.which("bash") is None or shutil.which("git") is None,
                 "bash and git are required to run the CI step")
class TierStepTest(unittest.TestCase):
    """AC3, AC5: ci.yml Gate 1b and template-ci.yml run the slow tier when the change touches a
    slow-tier path or the event is a push to `dev` or `main`; an event without a diff or a
    diff that cannot be computed runs it too (fail closed); every other run does not."""

    JOBS = ((CI, "quality-gate", "Gate 1b — Agent Policy & Skill Mirror"),
            (TEMPLATE_CI, "static", "Installed Policy Suite"))

    def steps(self):
        return [step_text(job_text(path, job), TIER_STEP) for path, job, _ in self.JOBS]

    def test_each_workflow_chooses_the_tier_before_its_policy_suite(self):
        for path, job, suite in self.JOBS:
            with self.subTest(workflow=path.name):
                names = step_names(job_text(path, job))
                self.assertIn(TIER_STEP, names)
                self.assertLess(names.index(TIER_STEP), names.index(suite))

    def test_both_workflows_run_the_same_step(self):
        ci, template = self.steps()
        self.assertEqual(ci, template)
        for line in ("EVENT_NAME: ${{ github.event_name }}", "EVENT_REF: ${{ github.ref }}",
                     "BASE: ${{ github.event.pull_request.base.sha || github.event.before }}"):
            self.assertIn(line, ci)

    def choose(self, event, changed=(), ref="refs/heads/feat/sprint-1-x", base="base",
               renamed=None, paths=None):
        """Run the step on a scratch repository whose head changes `changed`, with the step's
        SLOW_TIER_PATHS or `paths`; (GITHUB_ENV, the step's output)."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            env = {key: value for key, value in os.environ.items()
                   if not key.startswith(("GIT_", "TEST_TIER"))}
            env.update(GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.com",
                       GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.com",
                       GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")

            def git(*args):
                return subprocess.run(["git", *args], cwd=root, env=env, check=True,
                                      capture_output=True, text=True).stdout.strip()

            def write(path, text):
                (root / path).parent.mkdir(parents=True, exist_ok=True)
                (root / path).write_text(text)

            write("README.md", "base\n")
            write(".agents/policy/policy.py", "base\n")
            git("init", "-q")
            git("add", "--all")
            git("commit", "-q", "-m", "base")
            base_sha = git("rev-parse", "HEAD")
            for path in changed:
                write(path, "changed\n")
            if renamed:
                (root / renamed[1]).parent.mkdir(parents=True, exist_ok=True)
                git("mv", *renamed)
            git("add", "--all")
            git("commit", "-q", "--allow-empty", "-m", "head")
            github_env = root / "github_env"
            github_env.write_text("")
            env.update(EVENT_NAME=event, EVENT_REF=ref, GITHUB_ENV=str(github_env),
                       SLOW_TIER_PATHS=(" ".join(step_paths(self.steps()[0]))
                                        if paths is None else paths),
                       BASE={"base": base_sha, "none": "", "zero": ZERO,
                             "unknown": "1" * 40}[base])
            result = subprocess.run(["bash", "-eo", "pipefail", "-c", run_script(self.steps()[0])],
                                    cwd=root, env=env, capture_output=True, text=True,
                                    timeout=60, check=False)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            return github_env.read_text(), result.stdout + result.stderr

    def assertTier(self, tier, chosen):
        github_env, output = chosen
        self.assertEqual(github_env, "TEST_TIER=slow\n" if tier == "slow" else "", output)
        self.assertIn(f"Test tier: {tier}", output)

    def test_a_pull_request_that_touches_the_policy_runs_the_slow_tier(self):
        self.assertTier("slow", self.choose("pull_request", [".agents/policy/policy.py"]))
        self.assertTier("slow", self.choose("pull_request", [".agents/policy/tests/new.py"]))
        self.assertTier("slow", self.choose(
            "pull_request", renamed=(".agents/policy/policy.py", "scripts/policy.py")))

    def test_a_pull_request_that_touches_any_slow_tier_path_runs_the_slow_tier(self):
        # AC5: the workflows, the runner, and each script a slow test runs end to end.
        changes = [path + "new.yml" if path.endswith("/") else path for path in SLOW_TIER_PATHS]
        for path in changes + [".github/workflows/ci.yml"]:
            with self.subTest(path=path):
                self.assertTier("slow", self.choose("pull_request", [path]))
        self.assertTier("slow", self.choose(
            "pull_request", renamed=(".agents/policy/policy.py", "scripts/agent_launch.py")))

    def test_the_step_diffs_exactly_the_slow_tier_paths(self):
        ci, _ = self.steps()
        self.assertEqual(step_paths(ci), SLOW_TIER_PATHS)
        self.assertIn('"${paths[@]}"', run_script(ci))

    def test_without_the_path_list_every_change_runs_the_slow_tier(self):
        # An empty SLOW_TIER_PATHS diffs every path: a lost list never yields the fast tier.
        for paths in ("", " "):
            with self.subTest(paths=paths):
                self.assertTier("slow", self.choose("pull_request", ["README.md"], paths=paths))

    def test_a_pull_request_that_leaves_the_slow_tier_paths_alone_runs_the_fast_tier(self):
        self.assertTier("fast", self.choose(
            "pull_request", ["README.md", "scripts/x.py", ".agents/skills/x/SKILL.md",
                             ".agents/policy.md", ".github/scripts/x.py",
                             "scripts/run_tests.py.md", "tests/test_x.py"]))
        self.assertTier("fast", self.choose("pull_request"))

    def test_a_push_to_dev_or_main_runs_the_slow_tier(self):
        for branch in ("dev", "main"):
            with self.subTest(branch=branch):
                self.assertTier("slow", self.choose("push", ["README.md"],
                                                    ref=f"refs/heads/{branch}"))

    def test_a_push_to_another_branch_runs_the_slow_tier_only_for_a_policy_change(self):
        self.assertTier("fast", self.choose("push", ["README.md"]))
        self.assertTier("slow", self.choose("push", [".agents/policy/policy.py"]))
        for ref in ("refs/heads/devel", "refs/heads/feat/main", "refs/tags/dev"):
            with self.subTest(ref=ref):
                self.assertTier("fast", self.choose("push", ["README.md"], ref=ref))

    def test_without_a_diff_the_slow_tier_runs(self):
        cases = (("pull_request", "none"), ("pull_request", "zero"), ("pull_request", "unknown"),
                 ("push", "none"), ("push", "zero"), ("push", "unknown"),
                 ("schedule", "base"), ("workflow_dispatch", "base"), ("merge_group", "base"))
        for event, base in cases:
            with self.subTest(event=event, base=base):
                self.assertTier("slow", self.choose(event, ["README.md"], base=base))


def top_level_block(text, key):
    """The lines under the top-level `key:` of a workflow, comments and blank lines left out."""
    lines = text.splitlines()
    start = lines.index(f"{key}:")
    block = []
    for line in lines[start + 1:]:
        if line.strip() and not line.startswith((" ", "#")):
            break
        if line.strip() and not line.lstrip().startswith("#"):
            block.append(line)
    return block


def job_names(text):
    return [line.strip()[:-1] for line in top_level_block(text, "jobs")
            if line.startswith("  ") and not line.startswith("   ") and line.endswith(":")]


@unittest.skipUnless(TEMPLATE_CI.exists(), "project has no template workflows")
class NightlyWorkflowTest(unittest.TestCase):
    """AC4: template-nightly.yml runs both suites in the slow tier every night and on demand,
    on CI_RUNS_ON, with a time bound."""

    def setUp(self):
        self.assertTrue(NIGHTLY.is_file(), f"{NIGHTLY.name} is missing")
        self.text = NIGHTLY.read_text(encoding="utf-8")

    def test_it_runs_on_a_nightly_schedule_and_on_dispatch_only(self):
        triggers = top_level_block(self.text, "on")
        self.assertEqual([line.strip() for line in triggers
                          if line.startswith("  ") and not line.startswith("   ")],
                         ["schedule:", "workflow_dispatch:"])
        crons = [line.strip() for line in triggers if line.strip().startswith("- cron:")]
        self.assertEqual(len(crons), 1, triggers)
        fields = crons[0].split(":", 1)[1].strip().strip("'\"").split()
        # Once a day: a fixed minute and hour, every day of every month and week.
        self.assertEqual(len(fields), 5, crons)
        self.assertTrue(fields[0].isdigit() and fields[1].isdigit(), crons)
        self.assertEqual(fields[2:], ["*", "*", "*"], crons)

    def test_it_sets_the_slow_tier_for_every_job(self):
        self.assertIn("  TEST_TIER: slow", top_level_block(self.text, "env"))

    def test_it_runs_both_suites(self):
        for suite in (".agents/policy/tests", "tests"):
            with self.subTest(suite=suite):
                self.assertRegex(self.text, rf"(?m)^\s+run: python3 scripts/run_tests\.py -s "
                                            rf"{re.escape(suite)}$")

    def test_every_job_runs_on_ci_runs_on_with_a_time_bound(self):
        jobs = job_names(self.text)
        self.assertTrue(jobs)
        for job in jobs:
            with self.subTest(job=job):
                text = job_text(NIGHTLY, job)
                self.assertIn(f"\n    {CI_RUNS_ON}\n", text)
                self.assertRegex(text, r"(?m)^    timeout-minutes: [1-9]\d*$")

    def test_it_only_reads_the_repository(self):
        self.assertEqual(top_level_block(self.text, "permissions"), ["  contents: read"])


if __name__ == "__main__":
    unittest.main()
