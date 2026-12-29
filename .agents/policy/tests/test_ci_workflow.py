"""Tests for the pull request workflows: .github/workflows/ci.yml and pr-checks.yml.

The hygiene checks themselves (title, scopes, AI attribution) live in scripts/pr_checks.py and
are tested in test_pr_checks.py; these tests check how the workflows run them, the extension
points for projects (template ADR 0009), and the coverage gate step.

Run: python3 -m unittest discover -s .agents/policy/tests -v
"""
import importlib.util
import json
import os
import re
import shutil
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path

WORKFLOWS = Path(__file__).resolve().parents[3] / ".github" / "workflows"
WORKFLOW = WORKFLOWS / "ci.yml"
PR_CHECKS = WORKFLOWS / "pr-checks.yml"

# Text fields whose value is chosen by whoever opens the pull request.
UNTRUSTED_EXPRESSION = re.compile(
    r"\$\{\{\s*github\.(event\.pull_request\.(title|body|head\.(ref|label))|head_ref)\b"
)
ENV_MAPPING = re.compile(r"^\s*[A-Z_][A-Z0-9_]*: \$\{\{[^}]*\}\}\s*$")


def pull_request_types(text):
    """The `types:` list under the workflow's `pull_request:` trigger, or None for the default."""
    match = re.search(r"^  pull_request:\n(?:    #.*\n)*    types: \[([^\]]*)\]", text, re.MULTILINE)
    return None if match is None else [t.strip() for t in match.group(1).split(",")]


@unittest.skipUnless(WORKFLOW.exists() and PR_CHECKS.exists(), "project has no template workflows")
class UntrustedInputTest(unittest.TestCase):
    def test_pull_request_text_reaches_scripts_only_through_env(self):
        # Interpolating `${{ github.event.pull_request.title }}` into a `run:` script lets a
        # crafted title execute shell commands; an `env:` mapping passes it as data.
        for workflow in (WORKFLOW, PR_CHECKS):
            for number, line in enumerate(workflow.read_text().splitlines(), start=1):
                if UNTRUSTED_EXPRESSION.search(line):
                    with self.subTest(workflow=workflow.name, line=number):
                        self.assertRegex(line, ENV_MAPPING)


@unittest.skipUnless(WORKFLOW.exists() and PR_CHECKS.exists(), "project has no template workflows")
class WorkflowStructureTest(unittest.TestCase):
    def test_edits_rerun_only_the_hygiene_checks(self):
        # A title or body edit must not restart the full gate (and cancel a running one).
        self.assertNotIn("edited", pull_request_types(WORKFLOW.read_text()) or [])
        self.assertIn("edited", pull_request_types(PR_CHECKS.read_text()))

    def test_both_workflows_run_the_shared_hygiene_script(self):
        for workflow in (WORKFLOW, PR_CHECKS):
            with self.subTest(workflow=workflow.name):
                self.assertIn("python3 scripts/pr_checks.py", workflow.read_text())

    def test_the_timeout_comes_from_the_config_and_the_runner_does_not(self):
        # The runner is a repository variable, never committed code (template ADR 0044).
        text = WORKFLOW.read_text()
        self.assertNotIn("ci_runs_on", text)
        self.assertNotIn("needs.settings.outputs.runs-on", text)
        self.assertIn("ci_timeout_minutes", text)
        self.assertIn("timeout-minutes: ${{ fromJSON(needs.settings.outputs.timeout-minutes) }}", text)

    def test_the_settings_job_exposes_the_project_step_timeout(self):
        # #537 (template ADR 0053): read like ci_timeout_minutes, with its own default.
        text = WORKFLOW.read_text()
        self.assertIn('config.get("ci_setup_timeout_minutes") or 15', text)
        self.assertIn("setup-timeout-minutes: ${{ steps.read.outputs.setup-timeout-minutes }}", text)

    def test_project_setup_and_teardown_are_each_bounded(self):
        # #537: a composite action's own steps cannot set timeout-minutes, so the calling step
        # does; a live run failed a hung composite step at this bound and teardown still ran.
        text = WORKFLOW.read_text()
        for name in ("Project setup", "Project teardown"):
            with self.subTest(step=name):
                step = re.search(rf"^      - name: {name}\n((?:        .*\n)+)", text, re.MULTILINE)
                self.assertIsNotNone(step)
                self.assertIn("timeout-minutes: "
                              "${{ fromJSON(needs.settings.outputs.setup-timeout-minutes) }}\n",
                              step.group(1))

    def test_projects_extend_the_gate_through_their_own_actions(self):
        text = WORKFLOW.read_text()
        for action in ("project-setup", "project-teardown"):
            with self.subTest(action=action):
                self.assertIn(f"uses: ./.github/actions/{action}", text)
                self.assertIn(f"hashFiles('.github/actions/{action}/action.yml') != ''", text)
        self.assertIn("if: always() && hashFiles('.github/actions/project-teardown/action.yml')", text)

    def test_stack_specific_actions_are_not_in_the_template_gate(self):
        # GitHub downloads every action a job names before any step runs, even skipped ones.
        text = WORKFLOW.read_text()
        for action in ("rust-cache", "install-action", "setup-node", "login-action"):
            with self.subTest(action=action):
                self.assertNotIn(action, text)

    def test_python_is_set_up_only_on_hosted_runners(self):
        text = WORKFLOW.read_text()
        block = text[text.index("uses: actions/setup-python@") - 200:text.index("uses: actions/setup-python@")]
        self.assertIn("if: runner.environment == 'github-hosted'", block)


@unittest.skipUnless(WORKFLOW.exists(), "project has no template workflows")
class SettingsScriptTest(unittest.TestCase):
    """Runs the CI Settings job's own script on a config (#537, template ADR 0053)."""

    def resolve(self, config):
        """The script's result in a checkout holding `config`, raw JSON text, or None for none."""
        text = WORKFLOW.read_text()
        script = textwrap.dedent(re.search(r"<< 'PY'\n(.*?)^ *PY\n", text, re.S | re.M).group(1))
        with tempfile.TemporaryDirectory() as checkout:
            if config is not None:
                (Path(checkout) / ".agents").mkdir()
                (Path(checkout) / ".agents" / "config.json").write_text(config)
            return subprocess.run(["python3", "-c", script], cwd=checkout, text=True,
                                  capture_output=True)

    def outputs(self, config):
        result = self.resolve(config)
        self.assertEqual(result.returncode, 0, result.stderr)
        return dict(line.split("=", 1) for line in result.stdout.splitlines())

    def test_a_project_without_the_keys_gets_the_defaults(self):
        for config in (None, "{}"):
            with self.subTest(config=config):
                self.assertEqual(self.outputs(config), {"timeout-minutes": "60",
                                                        "setup-timeout-minutes": "15"})

    def test_a_configured_value_is_used(self):
        self.assertEqual(self.outputs('{"ci_setup_timeout_minutes": 30}'),
                         {"timeout-minutes": "60", "setup-timeout-minutes": "30"})

    def test_an_invalid_value_is_handled_as_for_the_job_timeout(self):
        # Zero and null take the default, so neither turns the bound off; text that is no
        # number fails CI Settings, so the gate does not run.
        output = {"ci_timeout_minutes": "timeout-minutes",
                  "ci_setup_timeout_minutes": "setup-timeout-minutes"}
        default = {"ci_timeout_minutes": "60", "ci_setup_timeout_minutes": "15"}
        for key in output:
            for value in ("0", "null"):
                with self.subTest(key=key, value=value):
                    self.assertEqual(self.outputs(f'{{"{key}": {value}}}')[output[key]], default[key])
            with self.subTest(key=key, value="text"):
                result = self.resolve(f'{{"{key}": "soon"}}')
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("ValueError", result.stderr)


ROOT = WORKFLOWS.parents[1]
# Workflows the template owns; a project's own workflows are its choice (template ADR 0009).
TEMPLATE_WORKFLOWS = ("ci.yml", "pr-checks.yml", "release.yml", "template-ci.yml",
                      "project-sync.yml", "template-project-sync.yml", "sprint-cleanup.yml")
# The Project Sync workflow, in the template or as installed by --with-project-sync.
PROJECT_SYNC = next((path for path in (ROOT / "components" / "project-sync" / "project-sync.yml",
                                        WORKFLOWS / "project-sync.yml") if path.exists()), None)
JOB_RUNNER_FIELD = re.compile(r"^    (runs-on|timeout-minutes):(.*)$")


def runner_files(root):
    """The workflow files whose runs-on must read a variable: all of them in the template
    checkout (marked by template-ci.yml, which the installer never writes), else only the
    template's own, plus the Project Sync component."""
    workflows = root / ".github" / "workflows"
    if (workflows / "template-ci.yml").exists():
        files = sorted(workflows.glob("*.yml"))
    else:
        files = [workflows / name for name in TEMPLATE_WORKFLOWS if (workflows / name).exists()]
    return files + sorted((root / "components" / "project-sync").glob("*.yml"))


RUNS_ON = re.compile(r"^\s*runs-on:(.*)$")
# The one form a job's runs-on takes: one or more repository variables, the first one set
# winning, else ubuntu-latest (#1329: Runner Image Tools reads its own variable first).
VARIABLE_RUNNER = re.compile(
    r"""^\$\{\{ fromJSON\(((?:vars\.[A-Z][A-Z0-9_]* \|\| )+)'("ubuntu-latest")'\) \}\}$""")
TEMPLATE_CI = WORKFLOWS / "template-ci.yml"


def resolve_runner(value, variables):
    """The runner GitHub picks for a runs-on value, given the repository variables.

    `vars.X || fallback` is the fallback when X is unset or empty; fromJSON parses the result.
    """
    match = VARIABLE_RUNNER.match(value.strip())
    if match is None:
        raise ValueError(f"not a variable runner: {value!r}")
    for name in re.findall(r"vars\.([A-Z][A-Z0-9_]*)", match.group(1)):
        if variables.get(name):
            return json.loads(variables[name])
    return json.loads(match.group(2))


def light_runner(variable):
    """The job-level runs-on line for a light job whose runner a repository variable chooses."""
    return f"    runs-on: ${{{{ fromJSON(vars.{variable} || '\"ubuntu-latest\"') }}}}"


@unittest.skipUnless(WORKFLOW.exists() and PR_CHECKS.exists(), "project has no template workflows")
class LightJobRunnerTest(unittest.TestCase):
    """Every job takes its runner from a repository variable, hosted by default (template ADRs 0012, 0044)."""

    def job_lines(self, path, job):
        lines = path.read_text().splitlines()
        start = lines.index(f"  {job}:")
        end = next((i for i in range(start + 1, len(lines)) if re.match(r"^  \S", lines[i])), len(lines))
        return lines[start:end]

    def test_settings_and_hygiene_use_ci_light_runs_on(self):
        for path, job in ((WORKFLOW, "settings"), (PR_CHECKS, "hygiene")):
            with self.subTest(job=job):
                self.assertIn(light_runner("CI_LIGHT_RUNS_ON"), self.job_lines(path, job))

    def test_the_gate_runs_on_ci_runs_on(self):
        # The heavy job's runner is a repository variable too (template ADR 0044).
        self.assertIn(light_runner("CI_RUNS_ON"), self.job_lines(WORKFLOW, "quality-gate"))

    @unittest.skipUnless(TEMPLATE_CI.exists(), "project has no template-ci.yml")
    def test_the_template_integrity_check_runs_on_ci_light_runs_on(self):
        # It only reads the other jobs' results (#1613 AC5).
        self.assertIn(light_runner("CI_LIGHT_RUNS_ON"),
                      self.job_lines(TEMPLATE_CI, "validate-template"))

    @unittest.skipUnless(TEMPLATE_CI.exists(), "project has no template-ci.yml")
    def test_template_integrity_sets_up_python_only_on_hosted_runners(self):
        text = TEMPLATE_CI.read_text()
        step = text.index("uses: actions/setup-python@")
        self.assertIn("if: runner.environment == 'github-hosted'", text[step - 200:step])

    def test_the_gate_resolves_the_variable_then_ubuntu_latest(self):
        jobs = [(WORKFLOW, "quality-gate")]
        jobs += [(TEMPLATE_CI, "static")] if TEMPLATE_CI.exists() else []
        cases = (({}, "ubuntu-latest"), ({"CI_RUNS_ON": ""}, "ubuntu-latest"),
                 ({"CI_RUNS_ON": '"self-hosted"'}, "self-hosted"),
                 ({"CI_RUNS_ON": '["self-hosted", "gpu"]'}, ["self-hosted", "gpu"]),
                 # The light-job variable never moves the heavy jobs.
                 ({"CI_LIGHT_RUNS_ON": '"self-hosted"'}, "ubuntu-latest"))
        for path, job in jobs:
            line = next(line for line in self.job_lines(path, job)
                        if line.startswith("    runs-on:"))
            for variables, expected in cases:
                with self.subTest(job=job, variables=variables):
                    self.assertEqual(resolve_runner(line.split(":", 1)[1], variables), expected)

    def test_no_job_hard_codes_its_runner(self):
        # Every runs-on reads a repository variable, with ubuntu-latest only as its fallback, so
        # moving CI to other runners and back never needs a PR (template ADR 0044).
        files = runner_files(ROOT)
        seen = 0
        for path in files:
            for number, line in enumerate(path.read_text().splitlines(), start=1):
                match = RUNS_ON.match(line)
                if match is not None:
                    seen += 1
                    with self.subTest(file=path.name, line=number):
                        self.assertRegex(match.group(1).strip(), VARIABLE_RUNNER)
        self.assertGreater(seen, 0)

    def test_an_installed_project_with_its_own_components_is_not_scanned(self):
        # Only the template has template-ci.yml. A project may have a components/ directory and
        # its own workflows with fixed runners (template ADR 0009): only the shipped ones count.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            workflows = root / ".github" / "workflows"
            workflows.mkdir(parents=True)
            (root / "components" / "mine").mkdir(parents=True)
            (root / "components" / "mine" / "build.yml").write_text("    runs-on: ubuntu-latest\n")
            (workflows / "deploy.yml").write_text("    runs-on: ubuntu-latest\n")
            (workflows / "ci.yml").write_text("    runs-on: ${{ fromJSON(vars.CI_RUNS_ON || '\"ubuntu-latest\"') }}\n")
            self.assertEqual(runner_files(root), [workflows / "ci.yml"])

    def test_the_template_checkout_scans_all_its_workflows(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            workflows = root / ".github" / "workflows"
            workflows.mkdir(parents=True)
            (workflows / "template-ci.yml").write_text("on: push\n")
            (workflows / "extra.yml").write_text("on: push\n")
            self.assertEqual(runner_files(root), [workflows / "extra.yml", workflows / "template-ci.yml"])

    def test_a_hard_coded_runner_does_not_resolve(self):
        for value in ("ubuntu-latest", "[self-hosted, gpu]",
                      "${{ fromJSON(needs.settings.outputs.runs-on) }}",
                      "${{ fromJSON(vars.CI_RUNS_ON || '\"self-hosted\"') }}"):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    resolve_runner(value, {})

    @unittest.skipIf(PROJECT_SYNC is None, "project sync is not installed")
    def test_project_sync_uses_project_sync_runs_on(self):
        self.assertIn(light_runner("PROJECT_SYNC_RUNS_ON"), self.job_lines(PROJECT_SYNC, "sync"))

    def test_no_job_runner_reads_step_outputs(self):
        # `steps` is not available in a job's runs-on or timeout-minutes: the job has no steps yet.
        files = [WORKFLOWS / name for name in TEMPLATE_WORKFLOWS if (WORKFLOWS / name).exists()]
        files += [PROJECT_SYNC] if PROJECT_SYNC is not None else []
        for path in files:
            for number, line in enumerate(path.read_text().splitlines(), start=1):
                match = JOB_RUNNER_FIELD.match(line)
                if match is not None:
                    with self.subTest(file=path.name, line=number):
                        self.assertNotIn("steps.", match.group(2))


README = ROOT / "README.md"
VARIABLE_READ = re.compile(r"""\bvars(?:\.|\[\s*['"])([A-Z][A-Z0-9_]*)\b""")
LISTED_VARIABLE = re.compile(r"^\| `([A-Z][A-Z0-9_]*)` \|")
LIST_VERSION = re.compile(r"^\*\*List version\*\*: \d+\.\d+\.\d+$", re.MULTILINE)


def runner_variables_section(text):
    """The `## Runner Variables` section of the README: its heading up to the next `## `."""
    start = text.index("\n## Runner Variables\n")
    end = text.find("\n## ", start + 1)
    return text[start:] if end == -1 else text[start:end]


def listed_variables(section):
    """{table heading: variable names} for each table of the section, by the `###` it sits under."""
    tables, heading = {}, None
    for line in section.splitlines():
        if line.startswith("### "):
            heading = line[4:].strip()
        match = LISTED_VARIABLE.match(line)
        if match is not None:
            tables.setdefault(heading, set()).add(match.group(1))
    return tables


def read_variables(files, runs_on_only=False):
    """The repository variables the workflow files read, or only those a runs-on line reads."""
    names = set()
    for path in files:
        for line in path.read_text().splitlines():
            if runs_on_only and RUNS_ON.match(line) is None:
                continue
            names.update(VARIABLE_READ.findall(line))
    return names


@unittest.skipUnless(TEMPLATE_CI.exists() and README.exists(), "not the template repository")
class RunnerVariablesListTest(unittest.TestCase):
    """README's Runner Variables section lists exactly the repository variables the template's
    workflows read, the stable list downstream tools rely on (#501, template ADR 0044)."""

    def setUp(self):
        self.section = runner_variables_section(README.read_text())
        self.tables = listed_variables(self.section)
        self.files = runner_files(ROOT)

    def test_the_section_has_a_version_line(self):
        self.assertRegex(self.section, LIST_VERSION)

    def test_every_variable_a_workflow_reads_is_listed(self):
        listed = set().union(*self.tables.values())
        self.assertEqual(read_variables(self.files) - listed, set())

    def test_every_listed_variable_is_read_by_a_workflow(self):
        listed = set().union(*self.tables.values())
        self.assertEqual(listed - read_variables(self.files), set())

    def test_the_runner_table_lists_exactly_the_runs_on_variables(self):
        self.assertEqual(self.tables.get("Runners", set()),
                         read_variables(self.files, runs_on_only=True))

    def test_a_variable_read_outside_runs_on_is_in_the_other_table(self):
        others = read_variables(self.files) - read_variables(self.files, runs_on_only=True)
        self.assertEqual(self.tables.get("Other variables", set()), others)


class RunnerVariablesParserTest(unittest.TestCase):
    """The helpers the list check uses, on fixed text, in every project."""

    def test_the_parser_finds_names_by_table(self):
        section = ("\n## Runner Variables\n\n**List version**: 1.2.3\n\n### Runners\n\n"
                   "| Variable | Jobs |\n|---|---|\n| `A_RUNS_ON` | x |\n\n"
                   "### Other variables\n\n| `B_MODE` | y |\n\n## Next\n\n| `C` | z |\n")
        found = listed_variables(runner_variables_section(section))
        self.assertEqual(found, {"Runners": {"A_RUNS_ON"}, "Other variables": {"B_MODE"}})
        self.assertRegex(runner_variables_section(section), LIST_VERSION)

    def test_read_variables_scans_every_expression(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "w.yml"
            path.write_text("    runs-on: ${{ fromJSON(vars.A_RUNS_ON || '\"ubuntu-latest\"') }}\n"
                            "    if: vars.B_MODE != 'none'\n")
            self.assertEqual(read_variables([path]), {"A_RUNS_ON", "B_MODE"})
            self.assertEqual(read_variables([path], runs_on_only=True), {"A_RUNS_ON"})

    def test_read_variables_finds_the_bracket_form(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "w.yml"
            path.write_text("    if: vars['A_MODE'] != 'none'\n"
                            "    runs-on: ${{ fromJSON(vars[\"B_RUNS_ON\"] || '\"x\"') }}\n")
            self.assertEqual(read_variables([path]), {"A_MODE", "B_RUNS_ON"})
            self.assertEqual(read_variables([path], runs_on_only=True), {"B_RUNS_ON"})


USES = re.compile(r"^\s*(?:-\s+)?uses:\s*(\S+)(.*)$")
PINNED = re.compile(r"^[\w.-]+/[\w./-]+@[0-9a-f]{40}$")
RELEASE_COMMENT = re.compile(r"^\s+# v\d+\.\d+\.\d+\s*$")


class ActionPinningTest(unittest.TestCase):
    """Third-party actions are pinned by commit, so projects can require SHA pins."""

    def test_third_party_actions_are_pinned_by_commit(self):
        files = [WORKFLOWS / name for name in TEMPLATE_WORKFLOWS if (WORKFLOWS / name).exists()]
        # Any depth: the installer seeds nested components such as project-setup/rust.
        files += sorted(path for pattern in ("components/**/*.yml", "components/**/*.yaml")
                        for path in ROOT.glob(pattern))
        if not files:
            self.skipTest("project has no template workflows")
        for path in files:
            for number, line in enumerate(path.read_text().splitlines(), start=1):
                match = USES.match(line)
                if match is None or match.group(1).startswith("./"):
                    continue
                with self.subTest(file=str(path.relative_to(ROOT)), line=number):
                    self.assertRegex(match.group(1), PINNED)
                    self.assertRegex(match.group(2), RELEASE_COMMENT)

    def test_javascript_actions_are_on_a_node24_major(self):
        # Older majors target Node.js 20, which GitHub has deprecated on its runners.
        node24 = {"actions/checkout": 5, "actions/setup-python": 6}
        files = [WORKFLOWS / name for name in TEMPLATE_WORKFLOWS if (WORKFLOWS / name).exists()]
        files += sorted(path for pattern in ("components/**/*.yml", "components/**/*.yaml")
                        for path in ROOT.glob(pattern))
        for path in files:
            for number, line in enumerate(path.read_text().splitlines(), start=1):
                match = USES.match(line)
                if match is None or match.group(1).split("@")[0] not in node24:
                    continue
                with self.subTest(file=str(path.relative_to(ROOT)), line=number):
                    major = int(re.search(r"# v(\d+)\.", match.group(2)).group(1))
                    self.assertGreaterEqual(major, node24[match.group(1).split("@")[0]])


TEMPLATE_SYNC = WORKFLOWS / "template-project-sync.yml"
COMPONENT_SYNC = ROOT / "components" / "project-sync" / "project-sync.yml"


def without_comments(text):
    return [line for line in text.splitlines() if line.strip() and not line.lstrip().startswith("#")]


@unittest.skipUnless(TEMPLATE_SYNC.exists() and COMPONENT_SYNC.exists(), "template repository only")
class TemplateProjectSyncTest(unittest.TestCase):
    """The template syncs its own board with the component's script and workflow (#109)."""

    def test_triggers_permissions_and_concurrency_match_the_component(self):
        def head(path):
            lines = without_comments(path.read_text())
            return lines[lines.index("on:"):lines.index("jobs:")]
        self.assertEqual(head(TEMPLATE_SYNC), head(COMPONENT_SYNC))

    def test_runner_and_actions_match_the_component(self):
        def picked(path):
            return [line.strip() for line in without_comments(path.read_text())
                    if line.strip().startswith(("runs-on:", "timeout-minutes:", "uses:",
                                                "GITHUB_TOKEN:", "PROJECT_TOKEN:",
                                                "PROJECT_OWNER:"))]
        self.assertEqual(picked(TEMPLATE_SYNC), picked(COMPONENT_SYNC))

    def test_it_runs_the_component_script_against_the_template_board(self):
        text = TEMPLATE_SYNC.read_text()
        self.assertIn("run: python3 components/project-sync/project_sync.py --apply "
                      "--close-merged --project 14", text)
        self.assertIn("            components/project-sync\n", text)


def is_workspace_root(path):
    """Whether a checkout `path:` still writes the runner's workspace root: empty, `.`, `./`,
    or `${{ github.workspace }}` with or without a trailing `/` (#1195)."""
    rest = re.sub(r"^\$\{\{\s*github\.workspace\s*\}\}", "", path.strip())
    return os.path.normpath(rest.lstrip("/") or ".") == "."


def indentation(line):
    return len(line) - len(line.lstrip(" "))


def mapping(lines):
    """The `key: value` lines of a block at its first line's indentation, values unquoted."""
    level, found = indentation(lines[0]), {}
    for line in lines:
        match = re.match(r"^([\w-]+):\s*(.*?)\s*(?:\s#.*)?$", line.strip())
        if indentation(line) == level and match:
            found[match.group(1)] = match.group(2).strip("'\"")
    return found


def workflow_steps(text):
    """Each step of each job as (job, name, {with input: value}, {step key: value}). Each
    block is read by its own indentation, so a workflow indented otherwise than the
    template's, or with its steps flush with `steps:`, is read the same (#1195)."""
    lines = [line.rstrip() for line in text.splitlines()
             if line.strip() and not line.lstrip().startswith("#")]
    start = next((i + 1 for i, line in enumerate(lines) if line == "jobs:"), len(lines))
    found, job, job_level, steps_level, item_level, current = [], None, None, None, None, None
    for line in lines[start:]:
        level, body = indentation(line), line.strip()
        if level == 0:
            break
        job_level = level if job_level is None else job_level
        if level <= job_level:
            heading = re.fullmatch(r"([\w-]+):", body)
            job = heading.group(1) if heading else None
            steps_level = item_level = current = None
        elif job is None:
            continue
        elif current is not None and level > item_level:
            current.append(line)
        elif (steps_level is not None and body.startswith("-") and level >= steps_level
              and item_level in (None, level)):
            # The item's dash becomes indentation, so its first key sits with the others.
            item_level, rest = level, body[1:].lstrip()
            current = [" " * (level + len(body) - len(rest)) + rest]
            found.append((job, current))
        else:
            current = None
            if steps_level is not None and level <= steps_level:
                steps_level = item_level = None
            if body == "steps:":
                steps_level = level
    steps = []
    for job, lines in found:
        keys = mapping(lines)
        level = indentation(lines[0])
        inputs, within = [], False
        for line in lines[1:]:
            if indentation(line) <= level:
                within = line.strip() == "with:"
            elif within:
                inputs.append(line)
        inputs = mapping(inputs) if inputs else {}
        name = keys.get("name") or keys.get("uses", "").split()[0]
        steps.append((job, name.strip(), inputs, keys))
    return steps


def shared_workspace_checkouts(path):
    """Each sparse checkout in a workflow that writes the workspace root (#1078): on a
    persistent runner the root stays sparse, and the next job there finds no full tree."""
    return [f"{path.name}: job `{job}`, step `{name}` sets sparse-checkout without a `path:` "
            "of its own" for job, name, inputs, _ in workflow_steps(path.read_text())
            if "sparse-checkout" in inputs and is_workspace_root(inputs.get("path", ""))]


class SparseCheckoutPathTest(unittest.TestCase):
    """A partial checkout keeps to a folder of its own, so the next job on a persistent
    self-hosted runner gets a full tree (#1078)."""

    def test_no_sparse_checkout_writes_the_workspace_root(self):
        files = runner_files(ROOT)
        self.assertTrue(files)
        self.assertEqual([problem for path in files
                          for problem in shared_workspace_checkouts(path)], [])

    def test_a_sparse_checkout_at_the_root_is_named_by_workflow_and_step(self):
        checkout = ("      - name: Fetch the config\n"
                    "        uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1"
                    " # v7.0.1\n"
                    "        with:\n"
                    "{path}"
                    "          sparse-checkout: .agents/config.json\n"
                    "      - name: Use it\n"
                    "        run: cat .agents/config.json\n")
        head = "on: push\njobs:\n  read:\n    runs-on: x\n    steps:\n"
        cases = (("", 1), ("          path: .\n", 1), ("          path: './'\n", 1),
                 ("          path: light\n", 0))
        for path_line, count in cases:
            with self.subTest(path=path_line), tempfile.TemporaryDirectory() as tmp:
                workflow = Path(tmp) / "light.yml"
                workflow.write_text(head + checkout.format(path=path_line))
                problems = shared_workspace_checkouts(workflow)
                self.assertEqual(len(problems), count, problems)
                for problem in problems:
                    self.assertIn("light.yml", problem)
                    self.assertIn("job `read`, step `Fetch the config`", problem)

    def test_a_workflow_indented_otherwise_is_read_the_same(self):
        # #1195 (AC6): the check reads each block by its own indentation, so a workflow
        # indented with four spaces, or with its steps flush with `steps:`, still fails.
        workflows = {
            "four spaces": ("on: push\n"
                            "jobs:\n"
                            "    read:\n"
                            "        runs-on: x\n"
                            "        steps:\n"
                            "            -   name: Fetch the config\n"
                            "                uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1\n"
                            "                with:\n"
                            "                    sparse-checkout: .agents/config.json\n"
                            "            -   name: Use it\n"
                            "                run: cat .agents/config.json\n"),
            "flush steps": ("on: push\n"
                            "jobs:\n"
                            " read:\n"
                            "  runs-on: x\n"
                            "  steps:\n"
                            "  - name: Fetch the config\n"
                            "    uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1\n"
                            "    with:\n"
                            "      # the config only\n"
                            "      sparse-checkout: .agents/config.json\n"
                            "  - name: Use it\n"
                            "    run: cat .agents/config.json\n"
                            "  timeout-minutes: 5\n"),
        }
        for label, text in workflows.items():
            with self.subTest(layout=label), tempfile.TemporaryDirectory() as tmp:
                workflow = Path(tmp) / "light.yml"
                workflow.write_text(text)
                problems = shared_workspace_checkouts(workflow)
                self.assertEqual(len(problems), 1, problems)
                self.assertIn("light.yml: job `read`, step `Fetch the config`", problems[0])

    def test_every_spelling_of_the_workspace_root_counts_as_the_root(self):
        # #1195 (AC7): `${{ github.workspace }}/` writes the root as `.` and `./` do.
        head = "on: push\njobs:\n  read:\n    runs-on: x\n    steps:\n"
        step = ("      - name: Fetch the config\n"
                "        uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1\n"
                "        with:\n"
                "          path: {path}\n"
                "          sparse-checkout: .agents/config.json\n")
        cases = (("${{ github.workspace }}", 1), ("${{ github.workspace }}/", 1),
                 ("'${{ github.workspace }}/'", 1), ("${{github.workspace}}/", 1),
                 ("./", 1), ("${{ github.workspace }}/light", 0), ("light/", 0))
        for path, count in cases:
            with self.subTest(path=path), tempfile.TemporaryDirectory() as tmp:
                workflow = Path(tmp) / "light.yml"
                workflow.write_text(head + step.format(path=path))
                self.assertEqual(len(shared_workspace_checkouts(workflow)), count, path)

    def checkout_and_next(self, path, job):
        """The sparse checkout of a job, after checking the next step runs in its folder."""
        steps = [step for step in workflow_steps(path.read_text()) if step[0] == job]
        index = next(i for i, step in enumerate(steps) if "sparse-checkout" in step[2])
        folder = steps[index][2].get("path", "")
        self.assertFalse(is_workspace_root(folder), f"{path.name}: {job}")
        self.assertEqual(steps[index + 1][3].get("working-directory"), folder,
                         f"{path.name}: {job}")
        return steps[index], steps[index + 1]

    @unittest.skipUnless(WORKFLOW.exists(), "project has no template workflows")
    def test_ci_settings_reads_the_config_from_its_folder(self):
        _, read = self.checkout_and_next(WORKFLOW, "settings")
        self.assertEqual(read[1], "Resolve the timeouts")

    @unittest.skipUnless(PROJECT_SYNC is not None, "project has no Project Sync workflow")
    def test_project_sync_runs_from_its_folder_with_the_same_ref_and_token_handling(self):
        for path in [path for path in (PROJECT_SYNC, TEMPLATE_SYNC) if path.exists()]:
            for job in ("sync", "sync-repository-secret"):
                with self.subTest(file=path.name, job=job):
                    checkout, run = self.checkout_and_next(path, job)
                    inputs = checkout[2]
                    self.assertEqual(inputs.get("ref"),
                                     "${{ github.event.repository.default_branch }}")
                    self.assertEqual(inputs.get("persist-credentials"), "false")
                    self.assertNotIn("token", inputs)
                    self.assertEqual(run[1], "Reconcile project board")
                    block = job_block(path, job)
                    self.assertIn("          GITHUB_TOKEN: ${{ github.token }}", block)
                    self.assertIn("          PROJECT_TOKEN: ${{ secrets.PROJECT_TOKEN }}", block)


SETUP_EXTENSIONS = ROOT / ".agents" / "skills" / "setup" / "references" / "8-project-extensions.md"


@unittest.skipUnless(SETUP_EXTENSIONS.exists(), "project has no setup skill")
class LightRunnerLabelNoteTest(unittest.TestCase):
    """Setup notes beside CI_LIGHT_RUNS_ON that light jobs on a persistent runner share the
    workspace with heavy jobs, and recommends a runner label of their own (#1078)."""

    def test_the_light_runner_bullet_recommends_a_label_of_their_own(self):
        bullet = next(line for line in SETUP_EXTENSIONS.read_text().splitlines()
                      if line.startswith("- ") and "`CI_LIGHT_RUNS_ON` moves" in line)
        self.assertIn("share the workspace with heavy jobs", bullet)
        self.assertIn("runner label of their own", bullet)


def trigger_branches(text, event):
    """The `branches:` list under the workflow's `event:` trigger."""
    match = re.search(rf"^  {event}:\n(?:    #.*\n)*    branches: \[([^\]]*)\]", text, re.MULTILINE)
    return None if match is None else [b.strip().strip("'\"") for b in match.group(1).split(",")]


@unittest.skipUnless(TEMPLATE_CI.exists(), "project has no template-ci.yml")
class TokenIsolationScanTest(unittest.TestCase):
    """The legacy-name scan covers every location the template ships."""

    def test_scan_covers_every_shipped_location(self):
        text = TEMPLATE_CI.read_text()
        step = text.split("- name: Verify Project Token Isolation", 1)[1]
        step = re.split(r"^      - name:", step, maxsplit=1, flags=re.MULTILINE)[0]
        scanned = re.search(r"git grep [^\n]*-- \\\n((?:[^\n]*\\\n)*[^\n]*)", step)
        self.assertIsNotNone(scanned)
        paths = {token for token in scanned.group(1).split() if token != "\\"}
        for shipped in SHIPPED_SCAN_PATHS:
            with self.subTest(path=shipped):
                self.assertIn(shipped, paths)

    def test_the_neo_scan_covers_every_shipped_location_and_fails_on_a_leak(self):
        # #804: the second scan (Neo, a supported runtime since template ADR 0058) names Neo
        # only on the AGENTS.md runtime line and the installer's Neo lines.
        step = TEMPLATE_CI.read_text().split("- name: Verify Project Token Isolation", 1)[1]
        step = re.split(r"^      - name:", step, maxsplit=1, flags=re.MULTILINE)[0]
        scanned = re.search(r"neo_hits=\$\(git grep -nI '\\bNeo\\b' -- \\\n((?:[^\n]*\\\n)*[^\n]*)\)",
                            step)
        self.assertIsNotNone(scanned, "no Neo scan in the token isolation step")
        paths = {token for token in scanned.group(1).split() if token != "\\"}
        for shipped in SHIPPED_SCAN_PATHS:
            with self.subTest(path=shipped):
                self.assertIn(shipped, paths)
        self.assertIn(r"grep -vE '^AGENTS\.md:[0-9]+:- Neo: '", step)
        self.assertIn(r"grep -vE '^scripts/install\.sh:[0-9]+:.*(adapter_neo|\.neo/)'", step)
        self.assertRegex(step, r'if \[ -n "\$neo_leaks" \]; then\n(?:[^\n]*\n){2}\s+exit 1')


SHIPPED_SCAN_PATHS = ("components", ".agents/skills", ".agents/config.json", "AGENTS.md",
                      "GEMINI.md", "CLAUDE.md", ".grok/rules", "VERSION", "scripts/install.sh")


@unittest.skipUnless(TEMPLATE_CI.exists(), "project has no template-ci.yml")
class ReducedInstallStepTest(unittest.TestCase):
    """#804: step 8 of the installer lifecycle (#745) deletes every unlisted runtime's project
    file, checks an update writes none back, and checks the shipped tests skip each unlisted
    runtime by name. Cursor is no runtime since Sprint 79d (#1390). Since #1765 it also removes
    the generated .grok/agents/, writes a project README.md, and runs the whole shipped suite."""

    UNLISTED = (".neo/config.toml", ".grok/hooks/policy.json")

    def setUp(self):
        text = TEMPLATE_CI.read_text()
        step = text.split("- name: Validate Installer Lifecycle", 1)[1]
        step = re.split(r"^      - name:", step, maxsplit=1, flags=re.MULTILINE)[0]
        self.assertIn("# 8. A reduced install", step)
        self.part = step.split("# 8. A reduced install", 1)[1]

    def line(self, prefix):
        found = [l.strip() for l in self.part.splitlines() if l.strip().startswith(prefix)]
        self.assertEqual(len(found), 1, f"one line starting {prefix!r} in step 8")
        return found[0]

    def test_it_lists_two_runtimes(self):
        self.assertIn("c['runtimes']=['claude','antigravity']", self.part)

    def test_it_deletes_every_unlisted_project_file(self):
        deleted = self.line('rm "$TEST_TARGET/').split()
        for rel in self.UNLISTED:
            with self.subTest(rel=rel):
                self.assertIn(f'"$TEST_TARGET/{rel}"', deleted)

    def test_the_update_writes_none_of_them_back(self):
        loop = self.line("for f in ").replace(";", " ").split()
        for rel in self.UNLISTED:
            with self.subTest(rel=rel):
                self.assertIn(rel, loop)
        self.assertIn('test ! -e "$TEST_TARGET/$f"', self.part)
        update = self.part.index("./scripts/install.sh --update")
        self.assertLess(self.part.index('rm "$TEST_TARGET/'), update)
        self.assertLess(update, self.part.index("for f in "))

    def test_the_shipped_tests_skip_each_unlisted_runtime_by_name(self):
        self.assertIn("test_adapter_neo test_adapter_grok", self.part)
        self.assertEqual(self.line("for runtime in "), "for runtime in neo grok; do")
        self.assertIn("skipped '$runtime is not listed in .agents/config.json → runtimes'",
                      self.part)

    def test_it_removes_the_generated_grok_agents_before_the_update(self):
        # #1765 AC5: the sync script writes .grok/agents/ only for a listed grok.
        removal = self.part.index(self.line('rm -r "$TEST_TARGET/.grok/agents"'))
        self.assertLess(removal, self.part.index("./scripts/install.sh --update"))
        self.assertIn(".grok/agents", self.line("for f in ").replace(";", " ").split())

    def test_it_writes_a_project_readme_without_a_runtime_table(self):
        # #1765 AC5, #1711: an installed project keeps a README.md of its own.
        readme = self.line("printf ")
        self.assertTrue(readme.endswith('> "$TEST_TARGET/README.md"'), readme)
        self.assertNotIn("| Grok Build |", readme)

    def test_it_runs_the_whole_shipped_suite_and_names_the_failed_modules(self):
        # #1765 AC5: every module, after the removal and the README, failing the step.
        run = self.line('(cd "$TEST_TARGET" && python3 scripts/run_tests.py')
        self.assertTrue(run.startswith(
            '(cd "$TEST_TARGET" && python3 scripts/run_tests.py -s .agents/policy/tests) || {'),
            run)
        self.assertIn("the failed modules above", run)
        self.assertTrue(run.endswith("exit 1; }"), run)
        for before in (self.line('rm -r "$TEST_TARGET/.grok/agents"'), self.line("printf ")):
            with self.subTest(before=before):
                self.assertLess(self.part.index(before), self.part.index(run))


@unittest.skipUnless(TEMPLATE_CI.exists(), "project has no template-ci.yml")
class AdapterFileChecksTest(unittest.TestCase):
    """#760, #1390: the checks that list the runtime adapter files know the Grok adapter rule,
    which replaced the Cursor rule."""

    def step(self, name):
        text = TEMPLATE_CI.read_text()
        step = text.split(f"- name: {name}", 1)[1]
        return re.split(r"^      - name:", step, maxsplit=1, flags=re.MULTILINE)[0]

    def test_the_neutrality_check_names_the_grok_rule(self):
        step = self.step("Validate Runtime Neutrality of Shared Layer")
        self.assertIn(".grok/rules/grok-adapter.md", step)

    def test_the_decision_reference_check_reads_the_grok_rule(self):
        self.assertIn('".grok/rules"', self.step("Validate Template Decision References"))


@unittest.skipUnless(TEMPLATE_CI.exists(), "project has no template-ci.yml")
class TemplateIntegrityTriggerTest(unittest.TestCase):
    """Template Integrity runs on every integration branch, not only on `main`."""

    def test_pull_requests_into_every_integration_branch_run_it(self):
        branches = trigger_branches(TEMPLATE_CI.read_text(), "pull_request")
        for branch in ("main", "dev", "feat/sprint-*", "proto/*"):
            with self.subTest(branch=branch):
                self.assertIn(branch, branches)

    def test_pushes_to_main_and_dev_run_it(self):
        branches = trigger_branches(TEMPLATE_CI.read_text(), "push")
        for branch in ("main", "dev"):
            with self.subTest(branch=branch):
                self.assertIn(branch, branches)

    def test_runs_share_a_concurrency_group(self):
        self.assertIn(
            "group: ${{ github.workflow }}-${{ github.event.pull_request.number || github.ref }}",
            TEMPLATE_CI.read_text(),
        )


def gate_parts():
    """The `tests/` parts as tests/test_gate_parts.py defines them (template checkout only)."""
    path = ROOT / "tests" / "test_gate_parts.py"
    spec = importlib.util.spec_from_file_location("template_gate_parts", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.PARTS


def job_step(job_text, name):
    """The text of the step `name` in a job, up to the next step."""
    step = job_text.split(f"- name: {name}\n", 1)[1]
    return re.split(r"^      - name:", step, maxsplit=1, flags=re.MULTILINE)[0]


# A step item of `steps:`: a dash at 6 spaces, followed by a space, a tab, or the line's end.
STEP_ITEM = re.compile(r"^(?=      -(?:\s|$))", re.MULTILINE)


def steps_body(job_text):
    """The body of a job's `steps:`, up to the first line at 4 spaces or less, or None."""
    match = re.search(r"^    steps:\n", job_text, re.MULTILINE)
    if match is None:
        return None
    body = job_text[match.end():]
    end = re.search(r"^ {0,4}[^\s#]", body, re.MULTILINE)
    return body if end is None else body[:end.start()]


def job_steps(job_text):
    """Each step of a job as (name, text), in order: one per `-` item of its `steps:`,
    whatever the item's first key and a bare `-` too (#1675). The text holds every key of
    the step at 8 spaces, its `name:` line too; a step without a name is named by its first
    line. Lines before the first item are not read here (record_order_problems refuses them)."""
    body = steps_body(job_text)
    if body is None:
        return []
    steps = []
    for item in STEP_ITEM.split(body)[1:]:
        text = " " * 8 + item[8:]
        name = re.search(r"^        name: (.*)$", text, re.MULTILINE)
        steps.append((name.group(1) if name else text.splitlines()[0].strip(), text))
    return steps


@unittest.skipUnless(TEMPLATE_CI.exists(), "project has no template-ci.yml")
class TemplateIntegrityJobsTest(unittest.TestCase):
    """The template tests run in one job through the parallel runner, and one check still
    reports the whole result (#658, #1613)."""

    CHECK = "Template Validation & Integrity"
    STATIC_STEPS = ("Validate Skill Frontmatter Integrity", "Validate Runtime Neutrality of Shared Layer",
                    "Validate Version and Changelog Integrity", "Validate Template Decision References",
                    "Validate One Home per Rule", "Project Sync Component Tests",
                    "Validate Installer Lifecycle (Fresh Install → Update)",
                    "Verify Project Token Isolation", "Installed Policy Suite")

    def setUp(self):
        self.text = TEMPLATE_CI.read_text()
        self.jobs = workflow_jobs(self.text)

    def test_the_jobs_are_the_static_job_the_parts_the_runner_image_and_the_check(self):
        self.assertEqual(sorted(self.jobs),
                         ["runner-image", "static", "template-tests", "validate-template"])

    def test_the_template_tests_run_in_one_job_through_the_runner(self):
        # #1613 AC2: one job instead of a matrix of the parts, every module of tests/ in its own
        # process through scripts/run_tests.py, so a push takes five fewer runner slots.
        job = self.jobs["template-tests"]
        self.assertNotIn("strategy:", job)
        self.assertNotIn("matrix", job)
        self.assertNotIn("unittest discover", job)
        runs = re.findall(r"^        run: (.*)$", job, re.MULTILINE)
        self.assertIn("python3 scripts/run_tests.py -s tests", runs)
        self.assertEqual([run for run in runs if "run_tests" in run],
                         ["python3 scripts/run_tests.py -s tests"])
        # The parts stay for the local gate (tests/test_gate_parts.py); CI no longer names them.
        for pattern in gate_parts():
            with self.subTest(part=pattern):
                self.assertNotIn(f"'{pattern}'", job)

    MAKE_STEP = "Check make for the Modules That Run It"

    def test_make_is_checked_only_for_the_modules_that_run_it(self):
        # #1613 AC2: the job's tool step checks no make; a step of its own does, for the modules
        # its hashFiles pattern names, which are exactly the tests/ modules that run make.
        job = self.jobs["template-tests"]
        steps = job_steps(job)
        names = [name for name, _ in steps]
        self.assertIn(self.MAKE_STEP, names)
        self.assertLess(names.index("Check CI Tools"), names.index(self.MAKE_STEP))
        self.assertLess(names.index(self.MAKE_STEP), names.index("Template Tests"))
        step = dict(steps)[self.MAKE_STEP]
        self.assertIn("run: scripts/ci_tools.sh make\n", step)
        pattern = re.search(r"^        if: hashFiles\('tests/([^']+)'\) != ''$", step, re.MULTILINE)
        self.assertIsNotNone(pattern, "the make step names its modules in a hashFiles condition")
        tests_dir = ROOT / "tests"
        modules = sorted(path.name for path in tests_dir.glob("test*.py"))
        run_make = [name for name in modules
                    if 'shutil.which("make")' in (tests_dir / name).read_text()]
        self.assertTrue(run_make)
        self.assertEqual(sorted(path.name for path in tests_dir.glob(pattern.group(1))), run_make)

    def test_the_static_job_runs_every_other_check(self):
        job = self.jobs["static"]
        for name in self.STATIC_STEPS:
            with self.subTest(step=name):
                self.assertIn(f"      - name: {name}\n", job)
        self.assertIn("run: python3 -m unittest discover -s components/project-sync/tests",
                      job_step(job, "Project Sync Component Tests"))

    def test_no_job_or_step_continues_on_error(self):
        self.assertNotIn("continue-on-error", self.text)

    def test_the_check_needs_every_job_and_runs_whatever_they_concluded(self):
        job = self.jobs["validate-template"]
        self.assertIn(f"    name: {self.CHECK}\n", job)
        self.assertIn("    needs: [static, template-tests, runner-image]\n", job)
        # `always()`: a failed or cancelled job still produces a failing check, never a skipped one.
        self.assertIn("    if: always()\n", job)
        self.assertEqual(sum(f"name: {self.CHECK}" in text for text in self.jobs.values()), 1)

    def test_the_check_passes_only_when_every_job_succeeded(self):
        # Or, on a PR the push run of the same commit gates (#1613 AC3), when every job was
        # skipped: the check still reports, and passes.
        script = job_step(self.jobs["validate-template"], "Require Every Job").split("run: |\n", 1)[1]
        script = textwrap.dedent(script)
        outcomes = ("success", "failure", "cancelled", "skipped", "")
        for gated in ("false", "true", ""):
            for static in outcomes:
                for parts in outcomes:
                    for image in outcomes:
                        with self.subTest(gated=gated, static=static, parts=parts, image=image):
                            env = dict(os.environ, STATIC_RESULT=static, PARTS_RESULT=parts,
                                       IMAGE_RESULT=image, PUSH_RUN_GATES=gated)
                            run = subprocess.run(["bash", "-e", "-c", script], env=env,
                                                 capture_output=True, text=True, check=False)
                            results = (static, parts, image)
                            expected = 0 if results == ("success",) * 3 or (
                                gated == "true" and results == ("skipped",) * 3) else 1
                            self.assertEqual(run.returncode, expected, run.stdout + run.stderr)
        step = job_step(self.jobs["validate-template"], "Require Every Job")
        self.assertIn("STATIC_RESULT: ${{ needs.static.result }}", step)
        self.assertIn("PARTS_RESULT: ${{ needs.template-tests.result }}", step)
        self.assertIn("IMAGE_RESULT: ${{ needs.runner-image.result }}", step)

    # Each job's runner (#1613 AC4 and AC5): the check only reads results, on the light runner;
    # Runner Image Tools reads its own variable first (#1329).
    JOB_RUNNERS = {
        "static": light_runner("CI_RUNS_ON"),
        "template-tests": light_runner("CI_RUNS_ON"),
        "runner-image": "    runs-on: ${{ fromJSON(vars.RUNNER_IMAGE_RUNS_ON || vars.CI_RUNS_ON"
                        " || '\"ubuntu-latest\"') }}",
        "validate-template": light_runner("CI_LIGHT_RUNS_ON"),
    }

    def test_each_job_runs_on_its_variable_and_sets_up_python_only_on_hosted_runners(self):
        self.assertEqual(sorted(self.JOB_RUNNERS), sorted(self.jobs))
        for job, text in self.jobs.items():
            with self.subTest(job=job):
                runners = re.findall(r"^    runs-on: .*$", text, re.MULTILINE)
                self.assertEqual(runners, [self.JOB_RUNNERS[job]])
                for step in text.split("uses: actions/setup-python@")[:-1]:
                    self.assertIn("if: runner.environment == 'github-hosted'", step[-200:])

    def test_every_job_sets_a_timeout(self):
        # #1613 AC5: a hung job ends at its own bound, not at GitHub's six hours.
        for job, text in self.jobs.items():
            with self.subTest(job=job):
                timeouts = re.findall(r"^    timeout-minutes: (\d+)$", text, re.MULTILINE)
                self.assertEqual(len(timeouts), 1, f"{job} sets no literal timeout-minutes")
                self.assertTrue(1 <= int(timeouts[0]) <= 60, timeouts[0])

    # The tools each job runs, checked (and on a self-hosted runner installed) by
    # scripts/ci_tools.sh before any step uses them (#673); make only in its own step (#1613).
    JOB_TOOLS = {"static": "python3 git", "template-tests": "python3 git"}

    def test_each_job_checks_its_tools_before_any_step_runs_them(self):
        for job, tools in self.JOB_TOOLS.items():
            with self.subTest(job=job):
                steps = job_steps(self.jobs[job])
                names = [name for name, _ in steps]
                self.assertIn("Check CI Tools", names)
                index = names.index("Check CI Tools")
                self.assertIn(f"run: scripts/ci_tools.sh {tools}\n", steps[index][1])
                # Only the checkout and the hosted-only Python set-up come first: neither runs a tool.
                self.assertEqual(names[:index], ["Checkout Repository", "Set up Python"])
                for name, text in steps[:index]:
                    self.assertNotIn("run:", text, name)

    def test_the_tool_step_runs_on_every_runner_and_installs_only_what_is_missing(self):
        # ci_tools.sh installs nothing when a tool is present, so hosted runs are unchanged.
        for job in self.JOB_TOOLS:
            with self.subTest(job=job):
                step = job_step(self.jobs[job], "Check CI Tools")
                self.assertNotIn("if:", step)
                self.assertNotIn("sudo", step)

    def test_the_check_job_runs_no_tool_and_so_checks_none(self):
        job = self.jobs["validate-template"]
        self.assertNotIn("actions/checkout", job)
        for tool in ("python3", "git ", "make"):
            self.assertNotIn(tool, job)

    def test_the_lifecycle_step_leaves_the_policy_suite_to_the_starter_makefile_test(self):
        step = job_step(self.jobs["static"], "Validate Installer Lifecycle (Fresh Install → Update)")
        self.assertIn('test -f "$TEST_TARGET/Makefile"', step)
        self.assertNotIn("make test", step)
        self.assertNotIn("make lint", step)
        # The starter test runs a slice of the policy suite (`make test` with POLICY_TESTS); the
        # policy part (`discover -s .agents/policy/tests`) runs the whole suite.
        starter = (ROOT / "tests" / "test_install_make.py").read_text()
        self.assertIn('self.make("lint")', starter)
        self.assertIn('self.make("test", f"POLICY_TESTS={POLICY_SLICE}")', starter)

    def test_the_installed_policy_suite_step_cleans_up_its_target_directory_on_exit(self):
        # #1056: the fresh install directory is removed via a trap on EXIT so that any exit
        # (success or failure) cleans it up without swallowing exit codes.
        step = job_step(self.jobs["static"], "Installed Policy Suite")
        self.assertRegex(step, r"TEST_TARGET=\$\(mktemp -d\)\n\s*trap 'rm -rf \"\$TEST_TARGET\"' EXIT\n")
        self.assertNotIn('rm -rf "$TEST_TARGET"', step.split("trap 'rm -rf \"$TEST_TARGET\"' EXIT", 1)[1])

    def test_the_installed_policy_suite_runs_in_one_command_through_the_runner(self):
        # #1613 AC1: the fresh install's own scripts/run_tests.py runs its whole suite in one
        # command, its modules in parallel, instead of a loop over the parts.
        step = job_step(self.jobs["static"], "Installed Policy Suite")
        script = step.split("run: |\n", 1)[1]
        self.assertEqual(re.findall(r"python3 scripts/run_tests\.py[^\n;]*", script),
                         ["python3 scripts/run_tests.py -s .agents/policy/tests"])
        self.assertLess(script.index('cd "$TEST_TARGET"'), script.index("scripts/run_tests.py"))
        for loop in ("test_suite_parts", "PARTS", "while ", "unittest discover"):
            with self.subTest(gone=loop):
                self.assertNotIn(loop, script)

    def install_fake(self, root, body):
        """A scripts/install.sh that writes a policy suite of one module and the real runner."""
        (root / "scripts").mkdir()
        installer = root / "scripts" / "install.sh"
        installer.write_text(f"""#!/bin/sh
target="$3"
mkdir -p "$target/.agents/policy/tests" "$target/scripts"
cp "{ROOT / 'scripts' / 'run_tests.py'}" "$target/scripts/run_tests.py"
cat << "EOF" > "$target/.agents/policy/tests/test_one.py"
import unittest
class T(unittest.TestCase):
    def test_one(self):
        {body}
EOF
""")
        installer.chmod(0o755)

    def run_installed_suite(self, body):
        step = job_step(self.jobs["static"], "Installed Policy Suite")
        script = textwrap.dedent(step.split("run: |\n", 1)[1])
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target_parent = root / "targets"
            target_parent.mkdir()
            self.install_fake(root, body)
            run = subprocess.run(["bash", "-e", "-c", script], cwd=str(root),
                                 env=dict(os.environ, TMPDIR=str(target_parent)),
                                 capture_output=True, text=True, check=False)
            # A failing run leaves the runner's failure log there by design (#1856).
            left = [path for path in target_parent.iterdir()
                    if not (path.name.startswith("run_tests-") and path.suffix == ".log")]
            self.assertEqual(left, [], "temporary install directory was not removed on exit")
            return run

    def test_the_installed_policy_suite_removes_target_on_failure_without_swallowing_error(self):
        # Given a failing module in the installed suite, the step still fails and its temporary
        # install directory is removed on exit (#1056).
        run = self.run_installed_suite('self.fail("intentional failure")')
        self.assertEqual(run.returncode, 1, run.stdout + run.stderr)
        self.assertIn("Error: the policy suite failed in a fresh install", run.stdout)
        self.assertIn("intentional failure", run.stdout + run.stderr)

    def test_the_installed_policy_suite_passes_when_every_module_passed(self):
        run = self.run_installed_suite("pass")
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertNotIn("Error:", run.stdout)


# The skip condition of Template Integrity's test jobs (#1613 AC3): the form of ci.yml's tested
# live on #542 (template ADR 0055), with the branches of this workflow's push filter.
TEMPLATE_SKIP_CONDITION = (
    "github.event_name != 'pull_request' || "
    "github.event.pull_request.head.repo.full_name != github.repository || "
    "!(github.head_ref == 'main' || github.head_ref == 'dev')"
)
TEMPLATE_TEST_JOBS = ("static", "template-tests", "runner-image")


def job_conditions(text):
    """Each job's `if: >-` condition on one line, by job id, for the jobs that have one."""
    found = {}
    for name, job in workflow_jobs(text).items():
        match = re.search(r"^    if: >-\n((?:      .*\n)+)", job, re.MULTILINE)
        if match is not None:
            found[name] = " ".join(match.group(1).split())
    return found


def template_drift(text):
    """What keeps a PR the test jobs skip from having a push run: a `push` key other than
    `branches`, jobs with different conditions, or branches only one side names."""
    keys = push_keys(text)
    if keys != ["branches"]:
        return [f"push holds {keys}, not only branches"]
    conditions = set(job_conditions(text).values())
    if len(conditions) != 1:
        return [f"the jobs hold {len(conditions)} conditions, not one"]
    return sorted(set(trigger_branches(text, "push")) ^ set(skipped_heads(conditions.pop())))


@unittest.skipUnless(TEMPLATE_CI.exists(), "project has no template-ci.yml")
class TemplateIntegrityOneRunPerCommitTest(unittest.TestCase):
    """#1613 AC3: a PR whose head branch is in the push filter takes its result from the push
    run of the same commit, as ci.yml does (template ADR 0055); the check still reports."""

    def setUp(self):
        self.text = TEMPLATE_CI.read_text()

    def test_every_test_job_carries_the_one_condition(self):
        self.assertEqual(job_conditions(self.text),
                         {job: TEMPLATE_SKIP_CONDITION for job in TEMPLATE_TEST_JOBS})

    def test_the_push_filter_and_the_skip_condition_name_the_same_branches(self):
        self.assertEqual(trigger_branches(self.text, "push"), ["main", "dev"])
        self.assertEqual(template_drift(self.text), [])

    def test_a_change_to_either_side_alone_is_drift(self):
        filter_line = "    branches: [main, dev]\n"
        # (old, new, how many to replace: -1 for every one).
        mutations = {
            "filter loses a branch": (filter_line, "    branches: [main]\n", 1),
            "filter gains a branch": (filter_line,
                                      "    branches: [main, dev, 'feat/sprint-**']\n", 1),
            "push gains paths": (filter_line, f"{filter_line}    paths: ['src/**']\n", 1),
            "condition loses a branch": ("!(github.head_ref == 'main' || github.head_ref == 'dev')",
                                         "!(github.head_ref == 'main')", -1),
            "condition gains a branch": ("github.head_ref == 'dev')",
                                         "github.head_ref == 'dev' || github.head_ref == 'rc')",
                                         -1),
            "one job's condition differs": ("github.head_ref == 'dev')\n",
                                            "github.head_ref == 'rc')\n", 1),
        }
        for name, (old, new, count) in mutations.items():
            with self.subTest(mutation=name):
                self.assertIn(old, self.text)
                self.assertNotEqual(template_drift(self.text.replace(old, new, count)), [])

    def test_a_pull_request_from_main_or_dev_skips_the_test_jobs(self):
        for head in ("main", "dev"):
            with self.subTest(head=head):
                self.assertFalse(settings_runs(TEMPLATE_SKIP_CONDITION, "pull_request", head))

    def test_every_other_pull_request_and_every_push_runs_them(self):
        # A sprint branch is not in this push filter: its PR into dev runs the jobs.
        for head in ("ci/ticket-92.4-parallel-template-integrity", "feat/sprint-92-fast-gates",
                     "docs/sprint-92-changelog", "hotfix/0.35.1-fix", "proto/demo"):
            with self.subTest(head=head):
                self.assertTrue(settings_runs(TEMPLATE_SKIP_CONDITION, "pull_request", head))
        for head in ("main", "dev"):
            with self.subTest(fork=head):
                self.assertTrue(settings_runs(TEMPLATE_SKIP_CONDITION, "pull_request", head,
                                              "fork/repo"))
        self.assertTrue(settings_runs(TEMPLATE_SKIP_CONDITION, "push"))

    def test_the_check_still_runs_and_knows_when_the_push_run_gates_the_commit(self):
        job = workflow_jobs(self.text)["validate-template"]
        self.assertNotIn("    if: >-\n", job)
        self.assertIn("    if: always()\n", job)
        step = job_step(job, "Require Every Job")
        match = re.search(r"^          PUSH_RUN_GATES: >-\n((?:            .*\n)+)", step,
                          re.MULTILINE)
        self.assertIsNotNone(match, "no PUSH_RUN_GATES mapping in the check's step")
        self.assertEqual(" ".join(match.group(1).split()),
                         f"${{{{ !({TEMPLATE_SKIP_CONDITION}) }}}}")


@unittest.skipUnless(TEMPLATE_CI.exists(), "project has no template-ci.yml")
class RunnerImageJobTest(unittest.TestCase):
    """ci_tools.sh runs in the upstream runner image paddock pins, by digest (#675)."""

    DIGEST_LINE = re.compile(
        r"^      RUNNER_IMAGE: ghcr\.io/actions/actions-runner@sha256:[0-9a-f]{64}$", re.MULTILINE)

    def setUp(self):
        self.job = workflow_jobs(TEMPLATE_CI.read_text())["runner-image"]

    def test_the_image_is_one_digest_in_one_job_level_line(self):
        self.assertEqual(len(self.DIGEST_LINE.findall(self.job)), 1)
        self.assertEqual(TEMPLATE_CI.read_text().count("actions-runner@sha256:"), 1)
        # No tag: outside comments the image is named only by its digest.
        self.assertNotIn("actions-runner:", "\n".join(without_comments(self.job)))
        # Every docker run names the image through the variable, never a second copy.
        runs = re.findall(r"docker run [^\n]*", self.job)
        self.assertEqual(len(runs), 2)
        for run in runs:
            with self.subTest(run=run):
                self.assertIn('-v "$PWD:/w:ro"', run)
                self.assertIn('"$RUNNER_IMAGE"', run)

    def test_the_bump_is_documented_next_to_the_digest(self):
        head = self.job.split("RUNNER_IMAGE:", 1)[0]
        self.assertIn("/etc/paddock/config.toml", head)
        self.assertIn("To bump it", head)
        # The comment above the job says where arm64 is covered.
        above = TEMPLATE_CI.read_text().split("\n  runner-image:\n", 1)[0].rsplit("\n\n", 1)[1]
        self.assertIn("arm64 is covered whenever the job's runner points at an arm64 paddock",
                      above)
        self.assertIn("RUNNER_IMAGE_RUNS_ON, else CI_RUNS_ON", above)
        self.assertIn("runs both cases directly", above)

    def test_a_runner_without_a_docker_daemon_fails_with_a_message(self):
        script = job_step(self.job, "Require a Docker Daemon").split("run: |\n", 1)[1]
        with tempfile.TemporaryDirectory() as bin_dir:
            fake = Path(bin_dir) / "docker"
            fake.write_text("#!/bin/sh\nexit 1\n")
            fake.chmod(0o755)
            env = dict(os.environ, PATH=f"{bin_dir}:{os.environ['PATH']}")
            run = subprocess.run(["bash", "-e", "-c", textwrap.dedent(script)], env=env,
                                 capture_output=True, text=True, check=False)
        self.assertEqual(run.returncode, 1, run.stdout + run.stderr)
        self.assertIn("::error::", run.stdout)
        self.assertIn("docker", run.stdout)

    def test_the_install_case_runs_ci_tools_as_on_a_self_hosted_runner(self):
        step = job_step(self.job, "Install make as on a Self-Hosted Runner")
        self.assertIn("-e RUNNER_ENVIRONMENT=self-hosted", step)
        self.assertIn("-u runner", step)
        self.assertIn("scripts/ci_tools.sh make", step)
        self.assertIn("make --version", step)

    def test_the_no_sudo_case_expects_exit_1_naming_make(self):
        step = job_step(self.job, "Fail Naming make Without Sudo")
        self.assertIn("-e RUNNER_ENVIRONMENT=self-hosted", step)
        self.assertIn("-u 65534:65534", step)
        script = textwrap.dedent(step.split("run: |\n", 1)[1])
        named = "ci_tools.sh: make is missing (no password-less sudo to install it)"
        cases = ((1, named, 0), (0, "", 1), (1, "ci_tools.sh: gh is missing", 1), (2, named, 1))
        for status, message, expected in cases:
            with self.subTest(status=status, message=message):
                with tempfile.TemporaryDirectory() as bin_dir:
                    fake = Path(bin_dir) / "docker"
                    fake.write_text(f"#!/bin/sh\necho '{message}' >&2\nexit {status}\n")
                    fake.chmod(0o755)
                    env = dict(os.environ, PATH=f"{bin_dir}:{os.environ['PATH']}",
                               RUNNER_IMAGE="image")
                    run = subprocess.run(["bash", "-e", "-o", "pipefail", "-c", script], env=env,
                                         capture_output=True, text=True, check=False)
                self.assertEqual(run.returncode, expected, run.stdout + run.stderr)

    HOSTED = "if: runner.environment == 'github-hosted'"
    SELF_HOSTED = "if: runner.environment != 'github-hosted'"
    HOSTED_STEPS = ("Require a Docker Daemon", "Pull the Pinned Runner Image",
                    "Install make as on a Self-Hosted Runner", "Fail Naming make Without Sudo")
    SELF_HOSTED_STEPS = ("Require Password-less Sudo", "Pick a Tool This Runner Lacks",
                         "Fail Naming the Tool Without Sudo on This Runner",
                         "Install the Tool on This Runner")

    def run_step(self, name, fakes, env=None, path_prefix_only=False):
        """Run a step's script with fake commands first on PATH; return the result."""
        script = textwrap.dedent(job_step(self.job, name).split("run: |\n", 1)[1])
        with tempfile.TemporaryDirectory() as bin_dir:
            for command, body in fakes.items():
                fake = Path(bin_dir) / command
                fake.write_text(f"#!/bin/sh\n{body}\n")
                fake.chmod(0o755)
            path = bin_dir if path_prefix_only else f"{bin_dir}:{os.environ['PATH']}"
            output = Path(bin_dir) / "github_output"
            output.write_text("")
            run_env = dict(os.environ, PATH=path, GITHUB_OUTPUT=str(output), **(env or {}))
            run = subprocess.run([shutil.which("bash"), "-e", "-o", "pipefail", "-c", script],
                                 env=run_env, cwd=TEMPLATE_CI.parents[2], capture_output=True,
                                 text=True, check=False)
            return run, output.read_text()

    def test_hosted_runners_use_docker_and_self_hosted_runners_run_in_place(self):
        # A paddock job runs inside the pinned image itself and has no Docker daemon (#682).
        for name in self.HOSTED_STEPS:
            with self.subTest(step=name):
                self.assertIn(self.HOSTED, job_step(self.job, name))
        for name in self.SELF_HOSTED_STEPS:
            with self.subTest(step=name):
                self.assertIn(self.SELF_HOSTED, job_step(self.job, name))

    def test_the_no_sudo_case_runs_before_the_install_on_a_self_hosted_runner(self):
        # Once the install ran, the tool is present and the no-sudo case could not fail.
        order = [self.job.index(f"- name: {name}\n") for name in self.SELF_HOSTED_STEPS]
        self.assertEqual(order, sorted(order))
        for name in self.SELF_HOSTED_STEPS[2:]:
            with self.subTest(step=name):
                self.assertIn("steps.pick.outputs.tool != ''", job_step(self.job, name))
                self.assertIn("TOOL: ${{ steps.pick.outputs.tool }}", job_step(self.job, name))

    def test_a_self_hosted_runner_without_sudo_fails_with_a_message(self):
        run, _ = self.run_step("Require Password-less Sudo", {"sudo": "exit 1"})
        self.assertEqual(run.returncode, 1, run.stdout + run.stderr)
        self.assertIn("::error::", run.stdout)
        self.assertIn("sudo", run.stdout)
        run, _ = self.run_step("Require Password-less Sudo", {"sudo": "exit 0"})
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)

    def test_the_tool_is_the_first_of_make_shellcheck_jq_the_runner_lacks(self):
        cases = (((), "tool=make\n", False), (("make",), "tool=shellcheck\n", True),
                 (("make", "shellcheck", "jq"), "", True))
        for present, expected, notice in cases:
            with self.subTest(present=present):
                run, output = self.run_step("Pick a Tool This Runner Lacks",
                                            {tool: "exit 0" for tool in present},
                                            path_prefix_only=True)
                self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
                self.assertEqual(output, expected)
                self.assertEqual("::notice::" in run.stdout, notice, run.stdout)

    def test_the_self_hosted_no_sudo_case_runs_as_nobody_and_expects_exit_1(self):
        step = job_step(self.job, "Fail Naming the Tool Without Sudo on This Runner")
        self.assertIn('sudo -n -u nobody env RUNNER_ENVIRONMENT=self-hosted PATH="$PATH"', step)
        named = "ci_tools.sh: make is missing (no password-less sudo to install it)"
        # The reason is required too: a missing tool without it is another failure.
        cases = ((1, named, 0), (0, "", 1), (1, "ci_tools.sh: gh is missing", 1), (2, named, 1),
                 (1, "ci_tools.sh: make is missing", 1))
        for status, message, expected in cases:
            with self.subTest(status=status, message=message):
                run, _ = self.run_step("Fail Naming the Tool Without Sudo on This Runner",
                                       {"sudo": f"echo '{message}' >&2\nexit {status}"},
                                       env={"TOOL": "make"})
                self.assertEqual(run.returncode, expected, run.stdout + run.stderr)

    def test_the_self_hosted_no_sudo_case_removes_its_temp_directory_when_it_fails(self):
        step = job_step(self.job, "Fail Naming the Tool Without Sudo on This Runner")
        self.assertRegex(step, r"mktemp -d /tmp/ci-tools\.XXXXXX\)\n\s*trap 'rm -r \"\$tools\"' EXIT\n")
        with tempfile.TemporaryDirectory() as tmp:
            run, _ = self.run_step("Fail Naming the Tool Without Sudo on This Runner",
                                   {"chmod": "exit 1"}, env={"TOOL": "make", "TMPDIR": tmp})
            self.assertNotEqual(run.returncode, 0, run.stdout + run.stderr)
            self.assertEqual(os.listdir(tmp), [])

    def test_the_self_hosted_no_sudo_case_copies_the_script_under_tmp_whatever_tmpdir_is(self):
        # paddock sets TMPDIR under directories user nobody cannot traverse (exit 126, #693).
        step = job_step(self.job, "Fail Naming the Tool Without Sudo on This Runner")
        self.assertIn("mktemp -d /tmp/ci-tools.XXXXXX", step)
        with tempfile.TemporaryDirectory() as outer:
            os.chmod(outer, 0o700)
            tmpdir = Path(outer) / "tmp"
            tmpdir.mkdir()
            record = Path(outer) / "record"
            body = f'echo "$@" > {record}\necho "ci_tools.sh: make is missing (no password-less ' \
                   f'sudo to install it)" >&2\nexit 1'
            run, _ = self.run_step("Fail Naming the Tool Without Sudo on This Runner",
                                   {"sudo": body}, env={"TOOL": "make", "TMPDIR": str(tmpdir)})
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            script = record.read_text().split()[-2]
        self.assertTrue(script.startswith("/tmp/ci-tools."), script)
        self.assertTrue(script.endswith("/ci_tools.sh"), script)

    def test_the_runner_is_its_own_variable_then_ci_runs_on_then_ubuntu_latest(self):
        # #1329 scope 1, #1613 AC4: nothing changes until RUNNER_IMAGE_RUNS_ON is set.
        line = next(line for line in self.job.splitlines() if line.startswith("    runs-on:"))
        value = line.split(":", 1)[1]
        cases = (({}, "ubuntu-latest"), ({"CI_RUNS_ON": '"self-hosted"'}, "self-hosted"),
                 ({"RUNNER_IMAGE_RUNS_ON": "", "CI_RUNS_ON": '["a"]'}, ["a"]),
                 ({"RUNNER_IMAGE_RUNS_ON": '["self-hosted", "linux"]', "CI_RUNS_ON": '["a"]'},
                  ["self-hosted", "linux"]),
                 ({"RUNNER_IMAGE_RUNS_ON": '"linux"'}, "linux"))
        for variables, expected in cases:
            with self.subTest(variables=variables):
                self.assertEqual(resolve_runner(value, variables), expected)

    DECIDE = "Decide Whether the Image Tools Run"
    BASE_SHA = "1" * 40

    def decide(self, base, fetch="exit 0", diff="", diff_status=0):
        """Run the decide step with a fake git; return the run, its outputs, and its summary."""
        log = tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False)
        log.write(diff)
        log.close()
        self.addCleanup(os.unlink, log.name)
        git = (f'case "$1" in\n  fetch) {fetch} ;;\n'
               f'  diff) cat "{log.name}"; exit {diff_status} ;;\n  *) exit 3 ;;\nesac')
        with tempfile.NamedTemporaryFile("r", suffix=".md", delete=False) as summary:
            self.addCleanup(os.unlink, summary.name)
        run, output = self.run_step(self.DECIDE, {"git": git},
                                    env={"BASE": base, "GITHUB_STEP_SUMMARY": summary.name})
        return run, output, Path(summary.name).read_text()

    def test_the_job_checks_out_then_decides_before_any_other_step(self):
        names = [name for name, _ in job_steps(self.job)]
        self.assertEqual(names[:2], ["Checkout Repository", self.DECIDE])
        step = job_step(self.job, self.DECIDE)
        self.assertIn("      id: changed\n", step)
        self.assertNotIn("if:", step)
        # The PR's base, else the push's before-commit (#1613 AC4).
        self.assertIn(
            "BASE: ${{ github.event.pull_request.base.sha || github.event.before }}", step)
        for name, text in job_steps(self.job)[2:]:
            with self.subTest(step=name):
                self.assertRegex(text, r"(?m)^        if: .*steps\.changed\.outputs\.run == 'true'")

    def test_a_change_to_the_script_or_the_workflow_runs_the_job(self):
        for changed in ("scripts/ci_tools.sh", ".github/workflows/template-ci.yml"):
            with self.subTest(changed=changed):
                run, output, summary = self.decide(self.BASE_SHA,
                                                   diff=f"README.md\n{changed}\ntests/x.py\n")
                self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
                self.assertEqual(output, "run=true\n")
                self.assertEqual(summary, "")

    def test_any_other_change_skips_the_job_with_a_summary_row(self):
        run, output, summary = self.decide(
            self.BASE_SHA, diff="README.md\nscripts/ci_tools.sh.bak\n.github/workflows/ci.yml\n")
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertEqual(output, "run=false\n")
        self.assertRegex(summary, r"(?m)^\| Runner Image Tools \| not run: .+\|$")
        self.assertIn(self.BASE_SHA, summary)

    def test_a_diff_it_cannot_compute_runs_the_job(self):
        # Fail closed: no base (a new branch's push), a base it cannot fetch, a failed diff.
        cases = {"no base": ("", "exit 0", 0), "a new branch": ("0" * 40, "exit 0", 0),
                 "fetch fails": (self.BASE_SHA, "exit 128", 0),
                 "diff fails": (self.BASE_SHA, "exit 0", 128)}
        for name, (base, fetch, diff_status) in cases.items():
            with self.subTest(case=name):
                run, output, summary = self.decide(base, fetch=fetch, diff="README.md\n",
                                                   diff_status=diff_status)
                self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
                self.assertEqual(output, "run=true\n")
                self.assertIn("::notice::", run.stdout)
                self.assertEqual(summary, "")

    def test_the_self_hosted_install_case_installs_and_runs_the_tool(self):
        step = job_step(self.job, "Install the Tool on This Runner")
        self.assertIn('RUNNER_ENVIRONMENT=self-hosted scripts/ci_tools.sh "$TOOL"', step)
        self.assertIn('"$TOOL" --version', step)


INSTALL_DECIDE = "Decide Whether the Install Tests Run"
INSTALL_STEPS = ("Validate Installer Lifecycle (Fresh Install → Update)", "Installed Policy Suite")


@unittest.skipUnless(TEMPLATE_CI.exists(), "project has no template-ci.yml")
@unittest.skipIf(shutil.which("bash") is None or shutil.which("git") is None,
                 "bash and git are required to run the CI step")
class InstallTestsSkipTest(unittest.TestCase):
    """#1619 AC4: the static job skips its install tests on a pull request that changes no path
    the installer or its tests read, and runs them on every other or doubtful run; the job,
    and so Template Validation & Integrity, still reports."""

    def setUp(self):
        self.job = workflow_jobs(TEMPLATE_CI.read_text())["static"]
        self.step = job_step(self.job, INSTALL_DECIDE)

    def paths(self):
        lines = [line.strip() for line in self.step.splitlines()
                 if line.strip().startswith("INSTALL_PATHS:")]
        self.assertEqual(len(lines), 1, self.step)
        return lines[0].split(":", 1)[1].strip()

    def decide(self, changed=(), event="pull_request", ref="refs/pull/1/merge", base="base",
               renamed=None, paths=None):
        """Run the step on a scratch repository whose head changes `changed`; (its outputs,
        its summary, its log)."""
        script = textwrap.dedent(self.step.split("run: |\n", 1)[1])
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            env = clean_environment()

            def git(*args):
                return subprocess.run(["git", *args], cwd=root, env=env, check=True,
                                      capture_output=True, text=True).stdout.strip()

            def write(path, text):
                (root / path).parent.mkdir(parents=True, exist_ok=True)
                (root / path).write_text(text)

            write("README.md", "base\n")
            write("scripts/install.sh", "base\n")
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
            output, summary = root / "github_output", root / "summary.md"
            output.write_text("")
            summary.write_text("")
            env.update(EVENT_NAME=event, EVENT_REF=ref, GITHUB_OUTPUT=str(output),
                       GITHUB_STEP_SUMMARY=str(summary),
                       INSTALL_PATHS=self.paths() if paths is None else paths,
                       BASE={"base": base_sha, "none": "", "zero": "0" * 40,
                             "unknown": "1" * 40}[base])
            run = subprocess.run(["bash", "-eo", "pipefail", "-c", script], cwd=root, env=env,
                                 capture_output=True, text=True, timeout=60, check=False)
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            return output.read_text(), summary.read_text(), run.stdout + run.stderr

    def test_the_step_decides_before_the_install_tests_which_follow_it(self):
        names = [name for name, _ in job_steps(self.job)]
        self.assertIn("      id: install\n", self.step)
        self.assertNotIn("if:", self.step)
        for line in ("EVENT_NAME: ${{ github.event_name }}", "EVENT_REF: ${{ github.ref }}",
                     "BASE: ${{ github.event.pull_request.base.sha || github.event.before }}"):
            self.assertIn(line, self.step)
        for name in INSTALL_STEPS:
            with self.subTest(step=name):
                self.assertLess(names.index(INSTALL_DECIDE), names.index(name))
                self.assertIn("        if: steps.install.outputs.run == 'true'\n",
                              job_step(self.job, name))

    def test_the_list_names_every_path_the_installer_or_its_tests_read(self):
        self.assertEqual(self.paths().split(),
                         [".agents/", ".claude/", ".github/", ".grok/", ".neo/", "components/",
                          "scripts/", "tests/", "AGENTS.md", "CLAUDE.md", "GEMINI.md",
                          "VERSION"])
        self.assertIn('"${paths[@]}"', self.step)

    def test_a_change_the_installer_reads_runs_the_install_tests(self):
        for path in (".agents/policy/policy.py", ".claude/settings.json", ".github/x.yml",
                     ".grok/rules/x.md", ".neo/config.toml", "components/x/y.md",
                     "scripts/install.sh", "tests/test_x.py", "AGENTS.md", "CLAUDE.md",
                     "GEMINI.md", "VERSION"):
            with self.subTest(path=path):
                output, summary, log = self.decide(["README.md", path])
                self.assertEqual(output, "run=true\n", log)
                self.assertEqual(summary, "")
        output, _, log = self.decide(renamed=("scripts/install.sh", "docs/install.sh"))
        self.assertEqual(output, "run=true\n", log)

    def test_a_change_it_does_not_read_skips_them_with_a_summary_row(self):
        output, summary, log = self.decide(["README.md", "CHANGELOG.md", "LICENSE",
                                            "docs/AGENTS.md", "docs/scripts/x.md"])
        self.assertEqual(output, "run=false\n", log)
        self.assertRegex(summary, r"(?m)^\| Install Tests \| not run: .+#1619.* \|$")
        self.assertIn("::notice::", log)

    def test_a_change_it_cannot_list_or_a_push_to_dev_or_main_runs_them(self):
        cases = (("pull_request", "refs/pull/1/merge", "none"),
                 ("pull_request", "refs/pull/1/merge", "zero"),
                 ("pull_request", "refs/pull/1/merge", "unknown"),
                 ("push", "refs/heads/dev", "base"), ("push", "refs/heads/main", "base"),
                 ("workflow_dispatch", "refs/heads/dev", "base"))
        for event, ref, base in cases:
            with self.subTest(event=event, ref=ref, base=base):
                output, summary, log = self.decide(["README.md"], event=event, ref=ref,
                                                   base=base)
                self.assertEqual(output, "run=true\n", log)
                self.assertEqual(summary, "")

    def test_without_the_path_list_every_change_runs_them(self):
        for paths in ("", " "):
            with self.subTest(paths=paths):
                output, _, log = self.decide(["README.md"], paths=paths)
                self.assertEqual(output, "run=true\n", log)


@unittest.skipUnless(WORKFLOW.exists(), "project has no .github/workflows/ci.yml")
class SprintTipTest(unittest.TestCase):
    """The gate runs on every push to a sprint branch, so a merged tip is verified (#142)."""

    def test_pushes_to_sprint_branches_run_the_gate(self):
        branches = trigger_branches(WORKFLOW.read_text(), "push")
        for branch in ("main", "dev", "feat/sprint-**"):
            with self.subTest(branch=branch):
                self.assertIn(branch, branches)

    def test_pull_requests_still_run_on_every_base(self):
        # No `branches:` filter under `pull_request:`: every PR is gated whatever its base.
        self.assertIsNone(trigger_branches(WORKFLOW.read_text(), "pull_request"))

    def test_a_newer_push_cancels_the_superseded_run_of_its_sprint_branch(self):
        text = WORKFLOW.read_text()
        # One group per PR, or per branch for a push, so only runs of the same branch compete;
        # a merge check of a PR has a group of its own (#1621, MergeCheckDispatchTest).
        self.assertIn(MERGE_GROUP, text)
        # PR runs cancel as before; sprint-branch pushes cancel too; main and dev never do.
        self.assertIn(
            "  cancel-in-progress: ${{ github.event_name == 'pull_request' || "
            "startsWith(github.ref, 'refs/heads/feat/sprint-') }}", text)

    def test_the_gate_uses_no_secrets(self):
        # A push to a sprint branch runs the same jobs as a PR: nothing beyond the token.
        self.assertNotRegex(WORKFLOW.read_text(), r"\$\{\{\s*secrets\.")

    def test_pr_hygiene_runs_only_for_pull_requests(self):
        # A push has no PR title or body; the hygiene script reads them from the PR event.
        self.assertIn('if [ "$EVENT_NAME" = "pull_request" ]; then\n  python3 scripts/pr_checks.py',
                      step_script("Gate 1 — Repository & Agent Hygiene"))


# The condition as tested live on #542. GitHub's handling of a skipped same-named check is known
# for this form only, so a change to it needs a new live test (template ADR 0055).
LIVE_TESTED_CONDITION = (
    "github.event_name != 'pull_request' || "
    "github.event.pull_request.head.repo.full_name != github.repository || "
    "!(github.head_ref == 'main' || github.head_ref == 'dev' || "
    "startsWith(github.head_ref, 'feat/sprint-'))"
)


def workflow_jobs(text):
    """Each job's text by its id."""
    parts = re.split(r"^  ([a-z][a-z0-9_-]*):\n", text[text.index("\njobs:\n"):], flags=re.MULTILINE)
    return dict(zip(parts[1::2], parts[2::2]))


def settings_condition(text):
    """The job-level `if: >-` of the `settings` job on one line, or None."""
    match = re.search(r"^    if: >-\n((?:      .*\n)+)", workflow_jobs(text)["settings"], re.MULTILINE)
    return None if match is None else " ".join(match.group(1).split())


def skipped_heads(condition):
    """The head branches the condition skips, written as a push filter would write them."""
    exact = re.findall(r"github\.head_ref == '([^']*)'", condition)
    prefixes = re.findall(r"startsWith\(github\.head_ref, '([^']*)'\)", condition)
    if condition.count("github.head_ref") != len(exact) + len(prefixes):
        raise ValueError(f"a clause on github.head_ref cannot be read: {condition}")
    return exact + [f"{prefix}**" for prefix in prefixes]


def push_keys(text):
    """The keys of the `push:` trigger, in order; none when it is missing or written inline."""
    match = re.search(r"^  push:\n((?:    .*\n|\n)*)", text, re.MULTILINE)
    return [] if match is None else re.findall(r"^    ([a-z-]+):", match.group(1), re.MULTILINE)


def filter_drift(text):
    """What keeps a skipped PR from having a push run: a `push` key other than `branches`, which
    would leave out a commit or a branch the condition skips, or the branches only one of the
    push filter and the skip condition names."""
    keys = push_keys(text)
    if keys != ["branches"]:
        return [f"push holds {keys}, not only branches"]
    return sorted(set(trigger_branches(text, "push")) ^ set(skipped_heads(settings_condition(text))))


def filter_covers(patterns, head):
    """Whether a push filter takes `head`, as GitHub's cheat sheet defines the wildcards: `*`
    does not match `/`, `**` does. Case is left exact: the docs do not state it."""
    def regex(pattern):
        parts = re.split(r"(\*\*|\*)", pattern)
        return "".join({"**": ".*", "*": "[^/]*"}.get(part, re.escape(part)) for part in parts)
    return any(re.fullmatch(regex(pattern), head) for pattern in patterns)


def settings_runs(condition, event, head_ref="", head_repo="owner/repo"):
    """The condition's value for one event: whether `settings`, and so the gate, runs."""
    values = {"github.event.pull_request.head.repo.full_name": head_repo, "github.event_name": event,
              "github.repository": "owner/repo", "github.head_ref": head_ref}
    for name, value in values.items():
        condition = condition.replace(name, repr(value))
    # GitHub ignores case when it compares strings, in `==`, `!=`, and `startsWith` alike.
    code = condition.replace("||", " or ").replace("!(", " not (").lower()
    return eval(code, {"startswith": str.startswith})  # the workflow's own text, four known names


@unittest.skipUnless(WORKFLOW.exists(), "project has no .github/workflows/ci.yml")
class OneGatePerCommitTest(unittest.TestCase):
    """A PR whose head the push filter covers takes its gate from the push run (#542)."""

    def test_the_condition_is_the_form_tested_live(self):
        self.assertEqual(settings_condition(WORKFLOW.read_text()), LIVE_TESTED_CONDITION)

    def test_the_push_filter_and_the_skip_condition_name_the_same_branches(self):
        self.assertEqual(filter_drift(WORKFLOW.read_text()), [])

    def test_a_change_to_either_side_alone_is_drift(self):
        text = WORKFLOW.read_text()
        filter_line = "branches: [main, dev, 'feat/sprint-**']"
        mutations = {
            "filter loses a branch": (filter_line, "branches: [main, 'feat/sprint-**']"),
            "filter loses the sprints": (filter_line, "branches: [main, dev]"),
            "filter gains a branch": (filter_line, "branches: [main, dev, 'feat/sprint-**', 'rc']"),
            "filter stops at a slash": (filter_line, "branches: [main, dev, 'feat/sprint-*']"),
            "filter becomes branches-ignore": (filter_line, "branches-ignore: [rc]"),
            "filter gains branches-ignore": (filter_line,
                                             f"{filter_line}\n    branches-ignore: [rc]"),
            "push gains paths": (filter_line, f"{filter_line}\n    paths: ['src/**']"),
            "push gains a paths list": (filter_line, f"{filter_line}\n    paths:\n      - 'src/**'"),
            "push gains paths-ignore": (filter_line, f"{filter_line}\n    paths-ignore: ['docs/**']"),
            "push is removed": (f"  push:\n    {filter_line}\n", ""),
            "condition loses a branch": ("github.head_ref == 'dev' || ", ""),
            "condition gains a branch": ("github.head_ref == 'dev' ||",
                                         "github.head_ref == 'dev' || github.head_ref == 'rc' ||"),
            "condition prefix widens": ("'feat/sprint-'", "'feat/'"),
        }
        for name, (old, new) in mutations.items():
            with self.subTest(mutation=name):
                self.assertIn(old, text)
                self.assertNotEqual(filter_drift(text.replace(old, new)), [])

    def test_a_head_clause_the_comparison_cannot_read_is_an_error(self):
        text = WORKFLOW.read_text().replace("github.head_ref == 'dev'",
                                            "contains(github.head_ref, 'dev')")
        with self.assertRaises(ValueError):
            filter_drift(text)

    def test_a_pull_request_from_a_push_covered_branch_skips_the_gate(self):
        condition = settings_condition(WORKFLOW.read_text())
        for head in ("main", "dev", "feat/sprint-32-m17-close"):
            with self.subTest(head=head):
                self.assertFalse(settings_runs(condition, "pull_request", head))

    def test_every_head_the_condition_skips_has_a_push_run(self):
        # A `/` after the prefix included: the condition's `startsWith` crosses it, so the filter
        # has to as well (decision 22 on #542).
        text = WORKFLOW.read_text()
        condition, filters = settings_condition(text), trigger_branches(text, "push")
        for head in ("main", "dev", "feat/sprint-32-m17-close", "feat/sprint-1-a/b",
                     "feat/sprint-1-a/b/c", "feat/sprint-"):
            with self.subTest(head=head):
                self.assertFalse(settings_runs(condition, "pull_request", head))
                self.assertTrue(filter_covers(filters, head))

    def test_a_head_differing_only_in_case_is_skipped_too(self):
        # The gap that stays: GitHub compares these names ignoring case, and whether the filter
        # does is not documented. `pr_checks.py` refuses such a head, and the merge helper and
        # `pr_wait.py` refuse a gate with only skipped entries (template ADR 0055).
        condition = settings_condition(WORKFLOW.read_text())
        for head in ("Dev", "MAIN", "Feat/Sprint-1-x"):
            with self.subTest(head=head):
                self.assertFalse(settings_runs(condition, "pull_request", head))

    def test_every_other_pull_request_still_runs_the_gate(self):
        condition = settings_condition(WORKFLOW.read_text())
        for head in ("fix/ticket-32.2-one-gate-per-commit", "docs/sprint-32-changelog",
                     "proto/demo", "hotfix/0.23.1-fix", "chore/hotfix-0.23.1-into-dev",
                     "feat/sprint"):
            with self.subTest(head=head):
                self.assertTrue(settings_runs(condition, "pull_request", head))

    def test_a_fork_pull_request_runs_the_gate_whatever_its_branch_is_called(self):
        # No push run of this repository covers a fork's commit.
        condition = settings_condition(WORKFLOW.read_text())
        for head in ("main", "dev", "feat/sprint-32-m17-close"):
            with self.subTest(head=head):
                self.assertTrue(settings_runs(condition, "pull_request", head, "fork/repo"))

    def test_a_push_always_runs_the_gate(self):
        condition = settings_condition(WORKFLOW.read_text())
        self.assertTrue(settings_runs(condition, "push"))

    def test_every_helper_names_the_job_the_workflow_reports(self):
        # A helper with another name would find no gate entry and read a skip as a pass.
        job = re.search(r"^    name: (.*)$", workflow_jobs(WORKFLOW.read_text())["quality-gate"],
                        re.MULTILINE).group(1)
        for script in ("agent_merge.py", "pr_wait.py", "tip_status.py"):
            with self.subTest(script=script):
                text = (WORKFLOW.parents[2] / "scripts" / script).read_text()
                self.assertEqual(re.findall(r'^GATE_JOB = "(.*)"', text, re.MULTILINE), [job])

    def test_pr_wait_names_the_settings_job_the_gate_needs(self):
        # pr_wait.py counts the missing-gate grace from this job's completion (#629).
        job = re.search(r"^    name: (.*)$", workflow_jobs(WORKFLOW.read_text())["settings"],
                        re.MULTILINE).group(1)
        text = (WORKFLOW.parents[2] / "scripts" / "pr_wait.py").read_text()
        self.assertEqual(re.findall(r'^SETTINGS_JOB = "(.*)"', text, re.MULTILINE), [job])

    def test_every_other_job_is_skipped_with_settings(self):
        # A job with no `needs`, or with its own `if:` such as `always()`, would run anyway.
        jobs = workflow_jobs(WORKFLOW.read_text())
        self.assertIn("quality-gate", jobs)
        for name, job in jobs.items():
            if name != "settings":
                with self.subTest(job=name):
                    self.assertRegex(job, r"(?m)^    needs: settings$")
                    self.assertNotRegex(job, r"(?m)^    if:")

    def test_the_skipped_job_keeps_the_required_check_name(self):
        # The rulesets require this name: the skipped entry must not hide the push run's.
        self.assertIn("    name: Universal Quality Gate\n",
                      workflow_jobs(WORKFLOW.read_text())["quality-gate"])


def step_script(name, path=None):
    """The `run: |` block of the step called `name` in `path` (ci.yml), without its indentation."""
    lines = (path or WORKFLOW).read_text().splitlines()
    start = next(i for i, line in enumerate(lines) if line.strip() == f"- name: {name}")
    run = next(i for i in range(start, len(lines)) if lines[i].strip() == "run: |")
    key_indent = len(lines[run]) - len(lines[run].lstrip())
    body = []
    for line in lines[run + 1:]:
        # The block ends at the first line indented no deeper than `run:` (a comment included).
        if line.strip() and len(line) - len(line.lstrip()) <= key_indent:
            break
        body.append(line)
    indent = min(len(line) - len(line.lstrip()) for line in body if line.strip())
    return "\n".join(line[indent:] for line in body) + "\n"


@unittest.skipUnless(WORKFLOW.exists(), "project has no .github/workflows/ci.yml")
@unittest.skipIf(shutil.which("bash") is None, "bash is required to run the CI step")
class CoverageThresholdCheckTest(unittest.TestCase):
    """Gate 4 warns when the coverage command does not visibly enforce the threshold."""

    def run_gate(self, command, threshold=85, makefile=None):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".agents").mkdir()
            config = {"coverage_command": command, "coverage_threshold": threshold}
            (root / ".agents" / "config.json").write_text(json.dumps(config))
            if makefile is not None:
                (root / "Makefile").write_text(makefile)
            summary = root / "summary.md"
            # Every stubbed command is `true` or a PATH shim, so `eval` runs nothing real.
            shim = root / "bin"
            shim.mkdir()
            for tool in ("make", "pytest"):
                (shim / tool).write_text("#!/bin/sh\nexit 0\n")
                (shim / tool).chmod(0o755)
            env = {**os.environ, "GITHUB_STEP_SUMMARY": str(summary),
                   "PATH": f"{shim}{os.pathsep}{os.environ['PATH']}"}
            result = subprocess.run(
                ["bash", "-eo", "pipefail", "-c", step_script("Gate 4 — Coverage Quality Gate")],
                cwd=root, env=env, capture_output=True, text=True, check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            return result.stdout + summary.read_text()

    def test_threshold_in_command_passes_without_warning(self):
        output = self.run_gate("pytest --cov --cov-fail-under=85")
        self.assertNotIn("::warning::", output)
        self.assertIn("| Coverage Gate | Passed |", output)

    def test_command_without_threshold_warns(self):
        for command in ("pytest --cov", "pytest --cov --cov-fail-under=850"):
            with self.subTest(command=command):
                output = self.run_gate(command)
                self.assertIn("::warning::", output)
                self.assertIn("Unverified threshold", output)

    def test_make_target_must_read_the_configured_threshold(self):
        reads = "T := $(shell python3 -c \"import json;print(json.load(open('.agents/config.json'))['coverage_threshold'])\")\n"
        self.assertNotIn("::warning::", self.run_gate("make coverage", makefile=reads))
        self.assertIn("::warning::", self.run_gate("make coverage", makefile="coverage:\n\ttrue\n"))
        self.assertIn("::warning::", self.run_gate("make coverage"))


GATE_3 = "Gate 3 — Unit & Integration Tests"


@unittest.skipUnless(WORKFLOW.exists(), "project has no .github/workflows/ci.yml")
@unittest.skipIf(shutil.which("bash") is None, "bash is required to run the CI step")
class TestsRunOnceTest(unittest.TestCase):
    """Gate 3 leaves the project's tests to Gate 4 when coverage_command runs them too, unless
    coverage_runs_tests is false (#1612)."""

    def run_gate(self, config):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".agents").mkdir()
            (root / ".agents" / "config.json").write_text(json.dumps(config))
            summary = root / "summary.md"
            summary.write_text("")
            env = {**os.environ, "GITHUB_STEP_SUMMARY": str(summary)}
            result = subprocess.run(["bash", "-eo", "pipefail", "-c", step_script(GATE_3)],
                                    cwd=root, env=env, capture_output=True, text=True,
                                    check=False)
            output = result.stdout + result.stderr
            self.assertEqual(result.returncode, 0, output)
            row = next(line for line in summary.read_text().splitlines()
                       if line.startswith("| Automated Tests |"))
            return (root / "tests-ran").exists(), row, output

    def test_gate_4_runs_the_tests_when_both_commands_are_set(self):
        # AC2: absent (or null) means true; the summary row names Gate 4 as the test run.
        both = {"test_command": "touch tests-ran", "coverage_command": "pytest --cov"}
        for config in (both, {**both, "coverage_runs_tests": True},
                       {**both, "coverage_runs_tests": None}):
            with self.subTest(config=config):
                ran, row, output = self.run_gate(config)
                self.assertFalse(ran, output)
                self.assertIn("| Skipped |", row)
                self.assertIn("Gate 4", row)
                self.assertIn("coverage_runs_tests", row)

    def test_false_runs_both_as_before(self):
        ran, row, output = self.run_gate({"test_command": "touch tests-ran",
                                          "coverage_command": "pytest --cov",
                                          "coverage_runs_tests": False})
        self.assertTrue(ran, output)
        self.assertIn("| Automated Tests | Passed |", row)

    def test_without_a_coverage_command_gate_3_runs_the_tests(self):
        for coverage in (None, "", "{{COVERAGE_COMMAND}}"):
            with self.subTest(coverage=coverage):
                config = {"test_command": "touch tests-ran"}
                if coverage is not None:
                    config["coverage_command"] = coverage
                ran, row, output = self.run_gate(config)
                self.assertTrue(ran, output)
                self.assertIn("| Automated Tests | Passed |", row)

    def test_a_value_that_is_not_true_or_false_runs_both_with_a_warning(self):
        # A doubtful switch never drops a test run.
        for value in ("false", 0, "yes"):
            with self.subTest(value=value):
                ran, row, output = self.run_gate({"test_command": "touch tests-ran",
                                                  "coverage_command": "pytest --cov",
                                                  "coverage_runs_tests": value})
                self.assertTrue(ran, output)
                self.assertIn("::warning::coverage_runs_tests", output)


GATE_1B = "Gate 1b — Agent Policy & Skill Mirror"
# The parallel test runner the gate and the starter `make test` call (#1612).
RUN_TESTS = ROOT / "scripts" / "run_tests.py"
# A test module that leaves a file behind, so a test sees which discovery ran.
PROBE_TEST = ("import unittest\n\n\n"
              "class ProbeTest(unittest.TestCase):\n"
              "    def test_probe(self):\n"
              "        open({marker!r}, 'w').close()\n")
# Variables a test must not inherit from the shell that runs it: its git identity and config,
# make's own, and the markers Gate 1b sets (AGENT_POLICY_TESTS_RAN, #987, and
# AGENT_POLICY_TESTS_SKIPPED, #1462).
INHERITED = ("GIT_", "MAKE", "MFLAGS", "AGENT_POLICY_TESTS_")


def clean_environment():
    env = {key: value for key, value in os.environ.items() if not key.startswith(INHERITED)}
    env.update(GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.com", GIT_COMMITTER_NAME="t",
               GIT_COMMITTER_EMAIL="t@example.com", GIT_CONFIG_GLOBAL=os.devnull,
               GIT_CONFIG_NOSYSTEM="1")
    return env


@unittest.skipUnless(WORKFLOW.exists(), "project has no .github/workflows/ci.yml")
@unittest.skipIf(shutil.which("bash") is None or shutil.which("git") is None,
                 "bash and git are required to run the CI step")
class PolicySuiteSkipTest(unittest.TestCase):
    """Gate 1b skips the policy suite for a pull request whose every changed path matches a
    product glob the project declares and none is an input of the suite (#987), and, when the
    project declares no `policy_skip_paths`, for a change whose every path is outside the
    governance paths (#1619); every other or doubtful run runs it, and a run tells later steps
    through GITHUB_ENV."""

    def run_gate(self, changed, config, event="pull_request", base="base", renamed=None,
                 succeeds=True, ref="refs/heads/feat/sprint-1-x", template=False):
        """Run Gate 1b on a scratch repository whose head changes `changed`. `base` names the
        event's base: the base commit, none, all zeros (a new branch's push), or a commit the
        history lacks and no remote serves (a shallow history that misses it). `template` adds
        template-ci.yml, which marks the template repository."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            env = clean_environment()

            def git(*args):
                return subprocess.run(["git", *args], cwd=root, env=env, check=True,
                                      capture_output=True, text=True).stdout.strip()

            def write(path, text):
                (root / path).parent.mkdir(parents=True, exist_ok=True)
                (root / path).write_text(text)

            write(".agents/policy/tests/test_probe.py", PROBE_TEST.format(marker="policy-ran"))
            write(".github/scripts/tests/test_probe.py", PROBE_TEST.format(marker="component-ran"))
            write("scripts/sync-claude-skills.sh", "#!/bin/sh\necho mirror checked\n")
            (root / "scripts" / "sync-claude-skills.sh").chmod(0o755)
            write("scripts/run_tests.py", RUN_TESTS.read_text())
            write(".agents/config.json",
                  config if isinstance(config, str) else json.dumps(config))
            write("src/app.py", "base\n")
            if template:
                write(".github/workflows/template-ci.yml", "name: Template Integrity\n")
            if renamed:
                write(renamed[0], "moved\n")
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
            summary, github_env = root / "summary.md", root / "github_env"
            summary.write_text("")
            github_env.write_text("")
            env.update(EVENT_NAME=event, EVENT_REF=ref, GITHUB_STEP_SUMMARY=str(summary),
                       GITHUB_ENV=str(github_env),
                       BASE={"base": base_sha, "none": "", "zero": "0" * 40,
                             "unknown": "1" * 40}[base])
            result = subprocess.run(["bash", "-eo", "pipefail", "-c", step_script(GATE_1B)],
                                    cwd=root, env=env, capture_output=True, text=True,
                                    check=False)
            self.assertEqual(result.returncode == 0, succeeds, result.stdout + result.stderr)
            return {"policy": (root / "policy-ran").exists(),
                    "component": (root / "component-ran").exists(),
                    "output": result.stdout + result.stderr,
                    "summary": summary.read_text(), "env": github_env.read_text()}

    def test_a_product_only_pull_request_skips_the_suite_naming_the_rule(self):
        # AC1: the summary names the rule; the component tests and the mirror check still run.
        gate = self.run_gate(["src/app.py", "web/index.html"],
                             {"policy_skip_paths": ["src/*", "web/*"]})
        self.assertFalse(gate["policy"], gate["output"])
        self.assertTrue(gate["component"], gate["output"])
        self.assertIn("mirror checked", gate["output"])
        self.assertIn("| Component Tests | Passed |", gate["summary"])
        self.assertIn("| Claude Skill Mirror | Passed |", gate["summary"])
        row = next(line for line in gate["summary"].splitlines()
                   if line.startswith("| Agent Policy Tests |"))
        self.assertIn("| Skipped |", row)
        self.assertIn("policy_skip_paths", row)
        self.assertIn("#987", row)
        self.assertNotIn("AGENT_POLICY_TESTS_RAN", gate["env"])

    def test_both_suites_run_through_the_parallel_runner(self):
        # #1612 AC1: one process per module, as many at once as the runner's CPUs (the
        # runner's default, so no -j is pinned here).
        script = step_script(GATE_1B)
        self.assertIn("python3 scripts/run_tests.py -s .agents/policy/tests\n", script)
        self.assertIn("python3 scripts/run_tests.py -s .github/scripts/tests\n", script)
        self.assertNotIn("unittest discover", script)
        self.assertNotRegex(script, r"run_tests\.py[^\n]* (-j|--jobs)")
        gate = self.run_gate(["README.md"], {"policy_skip_paths": ["src/*"]})
        self.assertTrue(gate["policy"] and gate["component"], gate["output"])
        self.assertEqual(len(re.findall(r"(?m)^total: 1 modules", gate["output"])), 2,
                         gate["output"])

    def test_a_change_to_any_suite_input_runs_it(self):
        # AC2: the suite reads these whatever a project's product globs say, so even `*`
        # (every path a product path) does not skip it.
        inputs = (".agents/policy/policy.py", ".claude/settings.json", ".github/workflows/ci.yml",
                  ".grok/rules/x.md", ".neo/config.toml", "scripts/x.py",
                  "components/x/y.md", "docs/guide.md", "tests/test_x.py", "README.md",
                  "CHANGELOG.md", "AGENTS.md", "CLAUDE.md", "Makefile", "CODEOWNERS")
        for path in inputs:
            with self.subTest(path=path):
                gate = self.run_gate(["src/app.py", path], {"policy_skip_paths": ["*"]})
                self.assertTrue(gate["policy"], gate["output"])
                self.assertIn("| Agent Policy Tests | Passed |", gate["summary"])

    def test_a_path_the_project_names_as_an_input_or_no_product_glob_matches_runs_it(self):
        product = {"policy_skip_paths": ["src/*"]}
        cases = ((["src/policy_rules.py"], {**product, "policy_test_paths": ["src/policy_*"]}),
                 (["src/app.py", "lib/b.py"], product))
        for changed, config in cases:
            with self.subTest(changed=changed, config=config):
                self.assertTrue(self.run_gate(changed, config)["policy"])

    def test_a_rename_out_of_a_suite_input_runs_it(self):
        # The old path of a renamed file counts as changed.
        gate = self.run_gate([], {"policy_skip_paths": ["src/*"]},
                             renamed=(".agents/notes.md", "src/notes.md"))
        self.assertTrue(gate["policy"], gate["output"])

    def test_every_other_or_doubtful_run_runs_it(self):
        # AC3: a push (to main, dev or a sprint branch), a schedule or dispatch, an unknown
        # base, an empty list of product globs, an unreadable key, or no changed path: the
        # suite runs. (No key at all is the default rule of #1619, below.)
        skip = {"policy_skip_paths": ["src/*"]}
        cases = ((["src/app.py"], skip, "push", "base"),
                 (["src/app.py"], skip, "schedule", "base"),
                 (["src/app.py"], skip, "workflow_dispatch", "base"),
                 (["src/app.py"], skip, "pull_request", "none"),
                 (["src/app.py"], skip, "pull_request", "unknown"),
                 (["src/app.py"], {"policy_skip_paths": []}, "pull_request", "base"),
                 (["src/app.py"], {"policy_skip_paths": "src/*"}, "pull_request", "base"),
                 (["src/app.py"], {**skip, "policy_test_paths": [3]}, "pull_request", "base"),
                 ([], skip, "pull_request", "base"))
        for changed, config, event, base in cases:
            with self.subTest(changed=changed, config=config, event=event, base=base):
                gate = self.run_gate(changed, config, event=event, base=base)
                self.assertTrue(gate["policy"], gate["output"])

    def test_a_run_tells_later_steps_through_github_env(self):
        # AC4: only a run that executed the discovery sets the marker.
        gate = self.run_gate(["README.md"], {"policy_skip_paths": ["src/*"]})
        self.assertTrue(gate["policy"])
        self.assertIn("AGENT_POLICY_TESTS_RAN=1\n", gate["env"])

    def test_a_skip_by_the_rule_tells_later_steps_the_suite_was_judged_unaffected(self):
        # #1462 AC1: the skip exports its own marker, and only that one.
        gate = self.run_gate(["src/app.py"], {"policy_skip_paths": ["src/*"]})
        self.assertFalse(gate["policy"], gate["output"])
        self.assertEqual(gate["env"], "AGENT_POLICY_TESTS_SKIPPED=1\n")

    def test_no_other_run_sets_the_skip_marker(self):
        # #1462 AC2: a run of the suite, an invalid key, and a failed step set no skip marker.
        skip = {"policy_skip_paths": ["src/*"]}
        cases = ((["README.md"], skip, "pull_request", "base"),
                 (["src/app.py"], skip, "push", "base"),
                 (["src/app.py"], skip, "pull_request", "unknown"),
                 (["src/app.py"], {"policy_skip_paths": "src/*"}, "pull_request", "base"),
                 (["src/app.py"], {**skip, "policy_test_paths": [3]}, "pull_request", "base"))
        for changed, config, event, base in cases:
            with self.subTest(changed=changed, config=config, event=event, base=base):
                gate = self.run_gate(changed, config, event=event, base=base)
                self.assertTrue(gate["policy"], gate["output"])
                self.assertNotIn("AGENT_POLICY_TESTS_SKIPPED", gate["env"])
        # A config the step cannot parse fails it before any decision: no marker at all.
        gate = self.run_gate(["src/app.py"], '{"policy_skip_paths": ["src/*"]', succeeds=False)
        self.assertFalse(gate["policy"], gate["output"])
        self.assertEqual(gate["env"], "")

    def test_the_base_comes_from_the_event_and_reaches_the_script_as_data(self):
        # The step compares the tested tree with the pull request's base commit, else the
        # push's before-commit, as Choose the Test Tier does (#1619); no expression is
        # interpolated into the script, and no PR code runs with a write token.
        block = "\n".join(job_block(WORKFLOW, "quality-gate"))
        step = block[block.index(f"- name: {GATE_1B}"):]
        step = step[:step.index("\n      - name:")]
        self.assertIn("          EVENT_NAME: ${{ github.event_name }}\n", step)
        self.assertIn("          EVENT_REF: ${{ github.ref }}\n", step)
        self.assertIn("          BASE: ${{ github.event.pull_request.base.sha || "
                      "github.event.before }}\n", step)
        self.assertNotIn("${{", step_script(GATE_1B))
        self.assertIn("--no-renames", step_script(GATE_1B))
        self.assertNotIn("pull_request_target", WORKFLOW.read_text())

    # The default rule (#1619): without a policy_skip_paths key, a change whose every path is
    # outside these skips the suite. A folder covers what is under it; a file only the root's.
    GOVERNANCE = (".agents/skills/x/SKILL.md", ".agents/policy/tests/x.py",
                  ".claude/settings.json", ".grok/rules/x.md", ".neo/config.toml",
                  ".github/workflows/ci.yml", "scripts/x.py", "AGENTS.md", "CLAUDE.md",
                  "GEMINI.md", "Makefile")
    PRODUCT = ["src/app.py", "web/index.html", "docs/guide.md", "tests/test_x.py", "README.md",
               "CHANGELOG.md", "components/x/y.md", "docs/AGENTS.md", "src/scripts/x.py"]

    def assertSkippedByDefault(self, gate):
        self.assertFalse(gate["policy"], gate["output"])
        self.assertTrue(gate["component"], gate["output"])
        self.assertIn("| Claude Skill Mirror | Passed |", gate["summary"])
        row = next(line for line in gate["summary"].splitlines()
                   if line.startswith("| Agent Policy Tests |"))
        self.assertIn("| Skipped |", row)
        self.assertIn("governance", row)
        self.assertIn("policy_skip_paths", row)
        self.assertIn("#1619", row)
        self.assertEqual(gate["env"], "AGENT_POLICY_TESTS_SKIPPED=1\n")

    def assertRan(self, gate):
        self.assertTrue(gate["policy"], gate["output"])
        self.assertIn("| Agent Policy Tests | Passed |", gate["summary"])
        self.assertEqual(gate["env"], "AGENT_POLICY_TESTS_RAN=1\n")

    def test_without_the_key_a_product_only_change_skips_the_suite_naming_the_rule(self):
        # #1619 AC1: a pull request, or a push to a branch other than dev or main, whose every
        # path is outside the governance list; the gate still reports with a summary row.
        self.assertSkippedByDefault(self.run_gate(self.PRODUCT, {}))
        self.assertSkippedByDefault(self.run_gate(["src/app.py"], {}, event="push"))
        self.assertSkippedByDefault(self.run_gate(["src/app.py"], {"policy_skip_paths": None}))

    def test_without_the_key_a_governance_change_runs_the_suite(self):
        # #1619 AC1, AC5: a scripts/ change, or any other governance path, runs it, where the
        # product change alone skips it.
        self.assertSkippedByDefault(self.run_gate(["src/app.py"], {}))
        for path in self.GOVERNANCE:
            with self.subTest(path=path):
                self.assertRan(self.run_gate(["src/app.py", path], {}))
        self.assertRan(self.run_gate(["scripts/x.py"], {}, event="push"))

    def test_without_the_key_a_path_the_project_names_as_an_input_runs_the_suite(self):
        # #1619 AC1: policy_test_paths adds to the governance list.
        self.assertRan(self.run_gate(["src/policy_rules.py"],
                                     {"policy_test_paths": ["src/policy_*"]}))
        # The old path of a renamed file counts as changed.
        self.assertRan(self.run_gate([], {}, renamed=("scripts/notes.md", "src/notes.md")))

    def test_without_the_key_a_change_it_cannot_list_runs_the_suite(self):
        # #1619 AC2, AC5: no base, a new branch's all-zero base, a base the shallow history
        # lacks and cannot fetch, no changed path, an unreadable policy_test_paths, a push to
        # dev or main, and any other event: the suite runs (fail closed), where the same
        # change, listed, skips it.
        self.assertSkippedByDefault(self.run_gate(["src/app.py"], {}))
        cases = (("pull_request", "none", "refs/pull/1/merge", ["src/app.py"], {}),
                 ("pull_request", "zero", "refs/pull/1/merge", ["src/app.py"], {}),
                 ("pull_request", "unknown", "refs/pull/1/merge", ["src/app.py"], {}),
                 ("push", "zero", "refs/heads/feat/x", ["src/app.py"], {}),
                 ("push", "unknown", "refs/heads/feat/x", ["src/app.py"], {}),
                 ("pull_request", "base", "refs/pull/1/merge", [], {}),
                 ("pull_request", "base", "refs/pull/1/merge", ["src/app.py"],
                  {"policy_test_paths": [3]}),
                 ("push", "base", "refs/heads/dev", ["src/app.py"], {}),
                 ("push", "base", "refs/heads/main", ["src/app.py"], {}),
                 ("schedule", "base", "refs/heads/main", ["src/app.py"], {}),
                 ("workflow_dispatch", "base", "refs/heads/feat/x", ["src/app.py"], {}),
                 ("merge_group", "base", "refs/heads/feat/x", ["src/app.py"], {}))
        for event, base, ref, changed, config in cases:
            with self.subTest(event=event, base=base, ref=ref, changed=changed, config=config):
                self.assertRan(self.run_gate(changed, config, event=event, base=base, ref=ref))

    def test_an_empty_list_always_runs_the_suite(self):
        # #1619 AC3: `[]` opts out of the default, which skips the same change without the key;
        # a set list keeps its pull-request-only rule.
        for event in ("pull_request", "push"):
            with self.subTest(event=event, key="none"):
                self.assertSkippedByDefault(self.run_gate(["src/app.py"], {}, event=event))
            with self.subTest(event=event):
                self.assertRan(self.run_gate(["src/app.py"], {"policy_skip_paths": []},
                                             event=event))
        self.assertRan(self.run_gate(["src/app.py"], {"policy_skip_paths": ["src/*"]},
                                     event="push"))

    def test_the_template_repository_takes_no_default(self):
        # Its policy suite reads README.md, CHANGELOG.md, components/ and tests/, so the
        # default rule applies downstream only: template-ci.yml marks the template.
        self.assertRan(self.run_gate(["README.md"], {}, template=True))
        self.assertRan(self.run_gate(["src/app.py"], {}, template=True))

    SKIP_NOTICE = "::notice::Agent policy tests skipped:"

    def test_a_skip_by_either_rule_writes_one_notice_annotation_naming_the_rule(self):
        # #1866 AC1: besides its log line and summary row, a skip writes one notice the API
        # serves on the job's check run (scripts/tip_status.py reads it), holding the rule.
        for config, marks in (({"policy_skip_paths": ["src/*"]}, ("policy_skip_paths", "#987")),
                              ({}, ("governance", "#1619"))):
            with self.subTest(config=config):
                gate = self.run_gate(["src/app.py"], config)
                self.assertFalse(gate["policy"], gate["output"])
                notices = [line for line in gate["output"].splitlines()
                           if line.startswith(self.SKIP_NOTICE)]
                self.assertEqual(len(notices), 1, gate["output"])
                for mark in marks:
                    self.assertIn(mark, notices[0])
                self.assertIn("Agent policy tests skipped:", gate["output"].replace(
                    notices[0], "", 1), "the log line stays")

    def test_a_run_of_the_suite_writes_no_skip_notice(self):
        # #1866 AC1: a run, by either rule's terms, writes no notice with that opening.
        for changed, config in ((["README.md"], {"policy_skip_paths": ["src/*"]}),
                                (["scripts/x.py"], {})):
            with self.subTest(changed=changed, config=config):
                gate = self.run_gate(changed, config)
                self.assertTrue(gate["policy"], gate["output"])
                self.assertNotIn(self.SKIP_NOTICE, gate["output"])


STARTER_MAKEFILE = ROOT / "components" / "starter-makefile" / "Makefile"


@unittest.skipUnless(STARTER_MAKEFILE.exists(), "template repository only")
@unittest.skipIf(shutil.which("make") is None, "make is required to run the starter Makefile")
class StarterMakefilePolicySkipTest(unittest.TestCase):
    """The starter's `make test` skips its policy run when Gate 1b already ran it (#987) or
    judged it unaffected (#1462)."""

    def make_test(self, marker, skipped=None, args=(), other=None):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            shutil.copy(STARTER_MAKEFILE, root / "Makefile")
            (root / "scripts").mkdir()
            shutil.copy(RUN_TESTS, root / "scripts" / "run_tests.py")
            tests = root / ".agents" / "policy" / "tests"
            tests.mkdir(parents=True)
            (tests / "test_probe.py").write_text(PROBE_TEST.format(marker="policy-ran"))
            (tests / "test_other.py").write_text(PROBE_TEST.format(marker="other-ran"))
            env = clean_environment()
            if marker is not None:
                env["AGENT_POLICY_TESTS_RAN"] = marker
            if skipped is not None:
                env["AGENT_POLICY_TESTS_SKIPPED"] = skipped
            result = subprocess.run(["make", "test", *args], cwd=root, env=env,
                                    capture_output=True, text=True, check=False)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            if other is not None:
                other.append((root / "other-ran").exists())
            return (root / "policy-ran").exists(), result.stdout

    def test_make_test_runs_the_policy_suite_through_the_parallel_runner(self):
        # #1612 AC3: the runner's summary line shows it ran every module; POLICY_TESTS still
        # limits the run to the matching modules.
        other = []
        ran, output = self.make_test(None, other=other)
        self.assertTrue(ran and other[-1], output)
        self.assertIn("python3 scripts/run_tests.py -s .agents/policy/tests", output)
        self.assertRegex(output, r"(?m)^total: 2 modules")
        ran, output = self.make_test(None, args=("POLICY_TESTS=test_probe.py",), other=other)
        self.assertTrue(ran, output)
        self.assertFalse(other[-1], output)
        self.assertRegex(output, r"(?m)^total: 1 modules")

    def test_make_test_skips_the_policy_run_only_when_the_gate_ran_it(self):
        for marker, runs in ((None, True), ("", True), ("0", True), ("1", False)):
            with self.subTest(marker=marker):
                ran, output = self.make_test(marker)
                self.assertEqual(ran, runs, output)
                if not runs:
                    self.assertIn("AGENT_POLICY_TESTS_RAN", output)

    def test_make_test_skips_the_policy_run_when_the_gate_judged_it_unaffected(self):
        # #1462 AC1: the skip marker set to 1 skips the run, naming the marker.
        ran, output = self.make_test(None, skipped="1")
        self.assertFalse(ran, output)
        self.assertIn("AGENT_POLICY_TESTS_SKIPPED", output)

    def test_make_test_runs_the_policy_suite_without_either_marker(self):
        # #1462 AC2: no marker, or any value but 1, runs the suite.
        for marker, skipped in ((None, None), (None, ""), (None, "0"), ("0", "yes")):
            with self.subTest(marker=marker, skipped=skipped):
                ran, output = self.make_test(marker, skipped=skipped)
                self.assertTrue(ran, output)


RELEASE = WORKFLOWS / "release.yml"
# A `${{ }}` expression inside a `run:` line: the shell would execute whatever it expands to.
RUN_EXPRESSION = re.compile(r"^\s*(?:-\s+)?run:.*\$\{\{")


def job_block(path, job):
    """The lines of `job` under `jobs:`, up to the next job."""
    lines = path.read_text().splitlines()
    start = lines.index(f"  {job}:")
    end = next((i for i in range(start + 1, len(lines)) if re.match(r"^  \S", lines[i])), len(lines))
    return lines[start:end]


@unittest.skipUnless(RELEASE.exists(), "project has no .github/workflows/release.yml")
class ReleaseWorkflowTest(unittest.TestCase):
    """Release Publishing tags and publishes on a push to main, with the narrowest token, and
    dry-runs on workflow_dispatch (#521, template ADR 0052)."""

    def setUp(self):
        self.text = RELEASE.read_text()
        self.lines = without_comments(self.text)

    def test_only_a_push_to_main_and_a_dispatch_trigger_it(self):
        head = self.lines[self.lines.index("on:") + 1:self.lines.index("permissions: {}")]
        self.assertEqual([line.strip() for line in head],
                         ["push:", "branches: [main]", "workflow_dispatch:"])
        for event in ("pull_request", "pull_request_target", "workflow_run", "issue_comment"):
            with self.subTest(event=event):
                self.assertNotIn(event, self.text)

    def test_the_top_level_token_has_no_permissions(self):
        self.assertIn("permissions: {}", self.lines)

    def test_only_the_publish_job_may_write_contents(self):
        publish = [line.strip() for line in job_block(RELEASE, "publish")]
        dry_run = [line.strip() for line in job_block(RELEASE, "dry-run")]
        self.assertIn("contents: write", publish)
        self.assertIn("contents: read", dry_run)
        self.assertEqual([line.strip() for line in self.lines].count("contents: write"), 1)
        self.assertIn("if: github.event_name == 'push' && github.ref == 'refs/heads/main'", publish)
        self.assertIn("if: github.event_name == 'workflow_dispatch'", dry_run)
        self.assertIn("persist-credentials: false", dry_run)
        # The publish checkout keeps no credential either: the project hook runs in this job,
        # and only the script's tag push reads the token (review of #527).
        self.assertIn("persist-credentials: false", publish)

    def test_only_the_steps_that_need_it_get_the_token(self):
        steps = "\n".join(job_block(RELEASE, "publish")).split("      - name: ")[1:]
        holders = [step.splitlines()[0] for step in steps if "GH_TOKEN" in step]
        self.assertEqual(holders, ["Check the release", "Tag and publish the release"])

    def test_the_jobs_run_the_tested_script_and_the_dispatch_only_dry_runs(self):
        dry_run = [line.strip() for line in job_block(RELEASE, "dry-run")]
        publish = [line.strip() for line in job_block(RELEASE, "publish")]
        self.assertEqual([line for line in dry_run if line.startswith("run:")],
                         ["run: bash scripts/ci_tools.sh python3 git 'gh>=2.45'",
                          "run: python3 scripts/release_publish.py --dry-run"])
        # The publish job's check is --plan: in manual mode it reports nothing to publish and
        # exits 0 without reading the release (review of #527). Its tool check comes first.
        self.assertEqual([line for line in publish if line.startswith("run:")],
                         ["run: |",
                          "run: python3 scripts/release_publish.py --plan",
                          "run: python3 scripts/release_publish.py"])

    def test_no_run_line_interpolates_an_expression(self):
        for number, line in enumerate(self.text.splitlines(), start=1):
            with self.subTest(line=number):
                self.assertNotRegex(line, RUN_EXPRESSION)

    def test_the_token_is_github_token_and_no_secret(self):
        self.assertNotRegex(self.text, r"\$\{\{\s*secrets\.")
        tokens = [line.strip() for line in self.lines if "TOKEN:" in line]
        self.assertEqual(set(tokens), {"GH_TOKEN: ${{ github.token }}"})

    def test_only_the_publish_job_runs_on_release_runs_on(self):
        # The dry run checks out any dispatched ref, an unmerged branch included, so it runs on
        # the light runner and RELEASE_RUNS_ON never runs code outside main (review of #527).
        self.assertIn(light_runner("RELEASE_RUNS_ON"), job_block(RELEASE, "publish"))
        self.assertIn(light_runner("CI_LIGHT_RUNS_ON"), job_block(RELEASE, "dry-run"))
        self.assertNotIn(light_runner("RELEASE_RUNS_ON"), job_block(RELEASE, "dry-run"))

    def test_the_project_hook_runs_before_the_tag_only_when_something_is_published(self):
        publish = [line.strip() for line in job_block(RELEASE, "publish")]
        plan = publish.index("run: python3 scripts/release_publish.py --plan")
        hook = publish.index("uses: ./.github/actions/project-release")
        self.assertLess(plan, hook)
        self.assertLess(hook, publish.index("run: python3 scripts/release_publish.py"))
        self.assertIn("if: steps.plan.outputs.action != 'none' && "
                      "hashFiles('.github/actions/project-release/action.yml') != ''", publish)
        self.assertIn("if: steps.plan.outputs.action != 'none'", publish)

    def test_a_release_run_is_never_cancelled(self):
        self.assertIn("  cancel-in-progress: false", self.text)


CLEANUP = WORKFLOWS / "sprint-cleanup.yml"


# The template must have it; an installed project from before #1494 may not.
@unittest.skipUnless(CLEANUP.exists() or TEMPLATE_CI.exists(),
                     "project has no .github/workflows/sprint-cleanup.yml")
class SprintCleanupWorkflowTest(unittest.TestCase):
    """The sprint cleanup workflow (#1494 AC7) runs the default branch's script on
    `pull_request_target` and checks out no PR code, holds only `contents: write`,
    `issues: write`, and `pull-requests: read`, which cover each call of the `--ci` path
    (#1643), pins each action by SHA, takes its runner from a repository variable, and
    keeps two cleanups of the same target apart with a concurrency group that no other run
    shares, so no unrelated event can replace a pending cleanup (#1560)."""

    # Only a merged PR from a sprint branch takes a group; the script judges it in full.
    IF = ("if: github.event_name != 'pull_request_target' || (github.event.pull_request.merged "
          "&& startsWith(github.event.pull_request.head.ref, 'feat/sprint-'))")
    # One group per sprint PR, one for a deleting dispatch, one for the listing runs.
    GROUP = ("group: sprint-cleanup-${{ github.event_name == 'pull_request_target' && "
             "format('pr-{0}', github.event.pull_request.number) || github.event_name == "
             "'workflow_dispatch' && inputs.delete && 'sweep-delete' || 'sweep-list' }}")

    def setUp(self):
        self.text = CLEANUP.read_text()
        self.lines = [line.strip() for line in without_comments(self.text)]

    def job(self):
        return [line.strip() for line in without_comments("\n".join(job_block(CLEANUP,
                                                                              "cleanup")))]

    def head(self):
        return self.lines[self.lines.index("on:") + 1:self.lines.index("permissions:")]

    def test_a_closed_pr_a_dispatch_and_a_weekly_schedule_trigger_it(self):
        head = self.head()
        self.assertEqual(head[:2], ["pull_request_target:", "types: [closed]"])
        self.assertIn("workflow_dispatch:", head)
        self.assertIn("schedule:", head)
        for event in ("pull_request:", "push:", "workflow_run:", "issue_comment:"):
            with self.subTest(event=event):
                self.assertNotIn(event, head)
        # The sweep deletes only when the maintainer starts it with delete: true.
        dispatch = head[head.index("workflow_dispatch:"):]
        for line in ("delete:", "type: boolean", "default: false"):
            with self.subTest(line=line):
                self.assertIn(line, dispatch)
        cron = re.search(r"^\s*- cron: '([^']+)'$", self.text, re.MULTILINE).group(1).split()
        self.assertEqual(len(cron), 5)
        self.assertEqual(cron[2:4], ["*", "*"])
        self.assertRegex(cron[4], r"^[0-6]$")

    def test_only_a_pr_closed_into_dev_or_a_proto_branch_triggers_it(self):
        # A ticket PR into its sprint branch or a release PR into main starts no run.
        head = self.head()
        self.assertEqual(head[:head.index("workflow_dispatch:")],
                         ["pull_request_target:", "types: [closed]",
                          "branches: [dev, 'proto/**']"])

    def test_the_job_skips_a_close_that_is_not_a_merged_sprint_pr(self):
        self.assertIn(self.IF, self.job())

    def test_only_cleanups_of_the_same_target_share_a_concurrency_group(self):
        # GitHub keeps one pending run per group and cancels it when a newer one queues, so
        # no workflow-level group: a skipped job takes none, and a run that deletes nothing
        # never shares a group with one that deletes.
        self.assertNotIn("concurrency:", self.lines[:self.lines.index("jobs:")])
        job = self.job()
        self.assertEqual(job.count("concurrency:"), 1)
        block = job[job.index("concurrency:") + 1:]
        self.assertEqual(block[:2], [self.GROUP, "cancel-in-progress: false"])

    # Each call of the `--ci` path of scripts/agents_clean.py, as its source writes it, and the
    # scope and level the workflow token needs for it (#1643).
    CI_CALLS = (
        ('["gh", "pr", "list"', "pull-requests", "read"),
        ('["git", "ls-remote", "--heads"', "contents", "read"),
        ('f"--force-with-lease=refs/heads/{branch}:{tip}"', "contents", "write"),
        ('self._gh("issue", "view"', "issues", "read"),
        ('f"repos/{{owner}}/{{repo}}/issues/{number}/comments"', "issues", "read"),
        ('"--method", "POST", f"repos/{{owner}}/{{repo}}/issues/{number}/comments"',
         "issues", "write"),
        ('f"repos/{{owner}}/{{repo}}/issues/comments/{comment_id}"', "issues", "write"),
    )
    LEVELS = {"none": 0, "read": 1, "write": 2}

    def permissions(self):
        start = self.lines.index("permissions:") + 1
        end = next(i for i in range(start, len(self.lines))
                   if not re.match(r"^[a-z-]+: \S+$", self.lines[i]))
        return dict(line.split(": ", 1) for line in self.lines[start:end])

    def test_the_token_holds_only_contents_and_issues_write_and_pull_request_reads(self):
        self.assertEqual(self.permissions(), {"contents": "write", "issues": "write",
                                              "pull-requests": "read"})
        # No job widens it.
        self.assertEqual(self.lines.count("permissions:"), 1)

    def test_the_token_covers_each_call_of_the_ci_path(self):
        # With a permissions block, a scope it omits is none: a call it does not cover fails
        # on the first real run (#1643: `gh pr list` without pull-requests: read).
        source = (WORKFLOWS.parents[1] / "scripts" / "agents_clean.py").read_text()
        granted = self.permissions()
        for call, scope, level in self.CI_CALLS:
            with self.subTest(call=call):
                self.assertIn(call, source)
                self.assertGreaterEqual(self.LEVELS[granted.get(scope, "none")],
                                        self.LEVELS[level], f"{scope}: {level}")

    def test_no_pr_code_is_checked_out(self):
        checkouts = [inputs for _, _, inputs, keys in workflow_steps(self.text)
                     if keys.get("uses", "").startswith("actions/checkout@")]
        self.assertGreater(len(checkouts), 0)
        for inputs in checkouts:
            with self.subTest(inputs=inputs):
                self.assertEqual(inputs.get("ref"), "${{ github.event.repository.default_branch }}")
                self.assertEqual(inputs.get("persist-credentials"), "false")
        # The job's `if` reads the head's name, as data in an expression, never a command.
        text = "\n".join(line for line in self.text.splitlines() if line.strip() != self.IF)
        for expression in ("github.event.pull_request.head", "github.head_ref", "refs/pull/",
                           "merge_commit_sha", "github.event.pull_request.title",
                           "github.event.pull_request.body"):
            with self.subTest(expression=expression):
                self.assertNotIn(expression, text)

    def test_each_action_is_pinned_by_sha(self):
        uses = [USES.match(line) for line in self.text.splitlines() if USES.match(line)]
        self.assertGreater(len(uses), 0)
        for match in uses:
            with self.subTest(action=match.group(1)):
                self.assertRegex(match.group(1), PINNED)
                self.assertRegex(match.group(2), RELEASE_COMMENT)

    def test_the_runner_comes_from_a_repository_variable(self):
        # The runner of the job that holds a write token and checks out only the default
        # branch, as Release Publishing's publish job (template ADR 0044).
        self.assertIn(light_runner("RELEASE_RUNS_ON"), job_block(CLEANUP, "cleanup"))
        self.assertIn("sprint-cleanup.yml", TEMPLATE_WORKFLOWS)

    def test_the_job_runs_the_tested_entry_with_the_workflow_token_only(self):
        runs = [line for line in self.lines if line.startswith("run:")]
        self.assertEqual(runs, ["run: bash scripts/ci_tools.sh python3 git 'gh>=2.45'",
                                "run: python3 scripts/agents_clean.py --ci"])
        self.assertNotRegex(self.text, r"\$\{\{\s*secrets\.")
        self.assertEqual({line for line in self.lines if "TOKEN:" in line},
                         {"GH_TOKEN: ${{ github.token }}"})
        for number, line in enumerate(self.text.splitlines(), start=1):
            with self.subTest(line=number):
                self.assertNotRegex(line, RUN_EXPRESSION)


INSTALLER = ROOT / "scripts" / "install.sh"


@unittest.skipUnless(INSTALLER.exists() and TEMPLATE_CI.exists(), "not the template repository")
class SprintCleanupShippedTest(unittest.TestCase):
    """The installer ships the sprint cleanup workflow with the template's other workflows
    (#1494 AC11); it acts only where the project sets remote_cleanup to ci, which its script
    checks (test_agents_clean.py)."""

    def test_the_installer_ships_the_workflow_with_the_other_workflows(self):
        text = INSTALLER.read_text()
        block = re.search(r"^  TEMPLATE_FILES\+=\(([^)]*)\)", text, re.MULTILINE)
        self.assertIsNotNone(block)
        shipped = block.group(1).split()
        self.assertIn(".github/workflows/release.yml", shipped)
        self.assertIn(".github/workflows/sprint-cleanup.yml", shipped)


GATE_TOOLS = "Check the gate's tools"
GATE_PROGRAMS = "Check the configured commands' programs"


def step_names(job_text):
    return re.findall(r"^      - name: (.+)$", job_text, re.MULTILINE)


def read_outputs(text):
    """The `name<<delimiter` and `name=value` entries of a GITHUB_OUTPUT file."""
    outputs, lines = {}, iter(text.splitlines())
    for line in lines:
        if "<<" in line:
            name, delimiter = line.split("<<", 1)
            outputs[name] = "\n".join(iter(lines.__next__, delimiter))
        elif "=" in line:
            name, value = line.split("=", 1)
            outputs[name] = value
    return outputs


@unittest.skipUnless(WORKFLOW.exists() and RELEASE.exists(), "project has no template workflows")
class ToolStepOrderTest(unittest.TestCase):
    """#674: each shipped job checks its tools (scripts/ci_tools.sh) before it uses them."""

    def test_the_gate_checks_its_tools_before_and_the_programs_after_project_setup(self):
        names = step_names(workflow_jobs(WORKFLOW.read_text())["quality-gate"])
        # The merge check's record step runs before any checked-out code (#1244).
        self.assertEqual(names[:7], ["Checkout Code", MERGE_STEP, "Set up Python", GATE_TOOLS,
                                     "Project setup", GATE_PROGRAMS,
                                     "Gate 1 — Repository & Agent Hygiene"])

    def test_the_hygiene_and_release_jobs_check_their_tools_first(self):
        cases = ((PR_CHECKS, "hygiene", "python3 git", "python3 scripts/pr_checks.py"),
                 (RELEASE, "dry-run", "python3 git 'gh>=2.45'",
                  "python3 scripts/release_publish.py"),
                 (RELEASE, "publish", "python3 git", "python3 scripts/release_publish.py"))
        for path, job, tools, first in cases:
            with self.subTest(job=job):
                text = "\n".join(job_block(path, job)) + "\n"
                self.assertLess(text.index(f"bash scripts/ci_tools.sh {tools}\n"), text.index(first))
                self.assertLess(text.index("uses: actions/checkout@"),
                                text.index("bash scripts/ci_tools.sh"))

    def test_project_setup_is_named_as_the_place_for_project_tools(self):
        for path in (WORKFLOW, PR_CHECKS, RELEASE):
            with self.subTest(workflow=path.name):
                self.assertIn(".github/actions/project-setup", path.read_text())


@unittest.skipUnless(WORKFLOW.exists() and RELEASE.exists(), "project has no template workflows")
@unittest.skipIf(shutil.which("bash") is None, "bash is required to run the CI step")
class ToolStepScriptTest(unittest.TestCase):
    """Runs the tool steps with a stub scripts/ci_tools.sh that records its arguments."""

    def run_step(self, name, config=None, fail="", path=None, env=None):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            if config is not None:
                (root / ".agents").mkdir()
                (root / ".agents" / "config.json").write_text(json.dumps(config))
            (root / "scripts").mkdir()
            calls = root / "calls"
            calls.touch()
            # The stub exits 1 for the one argument list in STUB_FAIL, as for a tool it cannot install.
            (root / "scripts" / "ci_tools.sh").write_text(
                f'echo "$*" >> "{calls}"\n[ "$*" != "$STUB_FAIL" ] || exit 1\n')
            output = root / "output"
            output.touch()
            result = subprocess.run(
                [shutil.which("bash"), "-eo", "pipefail", "-c", step_script(name, path)], cwd=root,
                env={**os.environ, "GITHUB_OUTPUT": str(output), "STUB_FAIL": fail, **(env or {})},
                capture_output=True, text=True, check=False)
            return result, calls.read_text().splitlines(), read_outputs(output.read_text())

    def test_the_gate_checks_python3_and_git_then_make_when_a_command_runs_it(self):
        cases = {"make test": ["python3 git", "make"],
                 "COVERAGE=1 make test": ["python3 git", "make"],
                 "cd app && make lint": ["python3 git", "make"],
                 "ruff check .; /usr/bin/make -C docs": ["python3 git", "make"],
                 "bash -c 'make test'": ["python3 git", "make"],
                 'sh -ec "cd app && make lint"': ["python3 git", "make"],
                 "env FOO=1 make test": ["python3 git", "make"],
                 "env -i PATH=/usr/bin /usr/bin/make": ["python3 git", "make"],
                 "bash -c 'echo make'": ["python3 git"],
                 "pytest -q": ["python3 git"],
                 "echo make && ruff check": ["python3 git"],
                 "{{TEST_COMMAND}}": ["python3 git"],
                 "": ["python3 git"]}
        for command, expected in cases.items():
            with self.subTest(command=command):
                result, calls, _ = self.run_step(GATE_TOOLS, {"test_command": command})
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(calls, expected)
        result, calls, _ = self.run_step(GATE_TOOLS)
        self.assertEqual((result.returncode, calls), (0, ["python3 git"]), result.stderr)

    def test_the_gate_records_each_configured_command_program(self):
        config = {"lint_command": "PYTHONPATH=src ruff check .", "test_command": "make test",
                  "coverage_command": "{{COVERAGE_COMMAND}}", "integration_test_command": "tox"}
        result, _, outputs = self.run_step(GATE_TOOLS, config)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(outputs["programs"], "lint_command\truff\ntest_command\tmake")

    def test_make_is_recorded_for_the_program_check_wherever_a_command_runs_it(self):
        cases = {"cd app && make lint": "test_command\tcd\ntest_command\tmake",
                 "bash -c 'make test'": "test_command\tbash\ntest_command\tmake",
                 "env FOO=1 make test": "test_command\tmake",
                 "make test": "test_command\tmake"}
        for command, expected in cases.items():
            with self.subTest(command=command):
                result, _, outputs = self.run_step(GATE_TOOLS, {"test_command": command})
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(outputs["programs"], expected)

    def test_env_split_string_is_split_into_the_command(self):
        # Review of #684: `env -S "make test"` runs make, not a program named "make test".
        for command in ('env -S "make test"', 'env --split-string="make test"',
                        'env -i -S "FOO=1 make test"'):
            with self.subTest(command=command):
                result, calls, outputs = self.run_step(GATE_TOOLS, {"test_command": command})
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(calls, ["python3 git", "make"])
                self.assertEqual(outputs["programs"], "test_command\tmake")

    def test_a_script_path_ends_the_shell_option_parsing(self):
        # Review of #684: in `bash script.sh -c make`, -c belongs to the script.
        result, calls, outputs = self.run_step(GATE_TOOLS, {"test_command": "bash script.sh -c make"})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls, ["python3 git"])
        self.assertEqual(outputs["programs"], "test_command\tbash")

    def test_a_command_value_that_is_not_a_string_is_skipped_with_a_warning(self):
        # Review of #684: no AttributeError traceback; the key is named.
        for value in (1, ["make", "test"], {"a": 1}, None):
            with self.subTest(value=value):
                result, calls, outputs = self.run_step(
                    GATE_TOOLS, {"lint_command": value, "test_command": "make test"})
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertNotIn("Traceback", result.stderr)
                self.assertEqual(outputs["programs"], "test_command\tmake")
                if value is not None:
                    self.assertIn("::warning::lint_command", result.stdout + result.stderr)

    def test_make_after_cd_that_cannot_be_installed_fails_the_program_check_naming_it(self):
        # Review of #684: `cd app && make lint` must not pass the check on `cd` alone.
        result, _, outputs = self.run_step(GATE_TOOLS, {"test_command": "cd app && make lint"},
                                           fail="make")
        self.assertEqual(result.returncode, 0, result.stderr)
        with tempfile.TemporaryDirectory() as empty:
            result, _, _ = self.run_step(GATE_PROGRAMS,
                                         env={"PROGRAMS": outputs["programs"], "PATH": empty})
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("::error::test_command runs make,", result.stdout)

    def test_python3_or_git_that_cannot_be_installed_fails_the_step(self):
        result, _, _ = self.run_step(GATE_TOOLS, {"test_command": "pytest"}, fail="python3 git")
        self.assertNotEqual(result.returncode, 0)

    def test_make_that_cannot_be_installed_is_left_to_project_setup(self):
        # The program check after Project setup fails, naming make, unless project setup installs it.
        result, _, _ = self.run_step(GATE_TOOLS, {"test_command": "make test"}, fail="make")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("::warning::", result.stdout)
        self.assertIn("make", result.stdout)

    def test_a_program_missing_after_project_setup_fails_naming_it(self):
        programs = "lint_command\tcd\ntest_command\tno-such-program-674"
        result, _, _ = self.run_step(GATE_PROGRAMS, env={"PROGRAMS": programs})
        self.assertEqual(result.returncode, 1)
        self.assertIn("::error::test_command runs no-such-program-674", result.stdout)
        self.assertNotIn("lint_command", result.stdout)

    def test_programs_on_path_pass(self):
        for programs in ("lint_command\tcd\ntest_command\tpython3", ""):
            with self.subTest(programs=programs):
                result, _, _ = self.run_step(GATE_PROGRAMS, env={"PROGRAMS": programs})
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_the_publish_job_checks_gh_only_when_it_publishes(self):
        # In manual mode the publish job reads no release, so a runner without gh still passes.
        # In ci mode it asks for gh 2.45, what release_publish.py runs (#1113, template ADR 0044).
        cases = (({"release_publishing": "ci"}, ["python3 git", "gh>=2.45"]),
                 ({"release_publishing": "manual"}, ["python3 git"]),
                 ({}, ["python3 git"]), (None, ["python3 git"]))
        for config, expected in cases:
            with self.subTest(config=config):
                result, calls, _ = self.run_step("Check the release tools", config, path=RELEASE)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(calls, expected)


MERGE_STEP = "Record the merge under test"
MERGE_REF = "ref: ${{ inputs.pr && format('refs/pull/{0}/merge', inputs.pr) || '' }}"
# Quoted: unquoted, YAML takes ` #` for the start of a comment and GitHub rejects the file.
MERGE_RUN_NAME = ("run-name: \"${{ inputs.pr && format('Merge check of PR #{0} at {1}', "
                  "inputs.pr, inputs.merge_sha) || '' }}\"")
MERGE_GROUP = ("  group: ${{ github.workflow }}-${{ github.event.pull_request.number || "
               "(inputs.pr && format('merge-{0}', inputs.pr)) || github.ref }}")
# A third-party action pinned by commit: it runs its own code, never a file of the checkout.
PINNED_ACTION = re.compile(r"[\w.-]+/[\w.-]+(?:/[\w./-]+)?@[0-9a-f]{40}")


def block_keys(text, indent):
    """{key: text} of the mapping keys at `indent` spaces in `text`: the rest of the key's line
    and every deeper line below it, up to the next line at that depth. A comment line at that
    depth or shallower belongs to no key."""
    blocks, key = {}, None
    for line in text.splitlines():
        stripped = line.lstrip(" ")
        depth = len(line) - len(stripped)
        if stripped.startswith("#") and depth <= indent:
            continue
        if stripped and depth <= indent:
            match = re.match(r"([A-Za-z_][\w-]*):(.*)$", stripped) if depth == indent else None
            key = match.group(1) if match else None
            if key:
                blocks[key] = match.group(2).strip() + "\n"
            continue
        if key is not None:
            blocks[key] += line + "\n"
    return blocks


def off_layout(text, indent):
    """The first line of `text` that block_keys would read as part of no key at `indent`: a
    line shallower than `indent`, a line at `indent` that is no plain `key:`, or a deeper line
    before any key. None when every non-blank, non-comment line belongs to a key there."""
    key = False
    for line in text.splitlines():
        stripped = line.lstrip(" ")
        depth = len(line) - len(stripped)
        if not stripped or (stripped.startswith("#") and depth <= indent):
            continue
        if depth == indent:
            key = re.match(r"[A-Za-z_][\w-]*:(?:\s|$)", stripped) is not None
        if depth < indent or not key:
            return line.strip()
    return None


def step_layout_problem(step):
    """Why the step text of job_steps is not in the canonical layout record_order_problems
    reads (#1675), or None: its keys at exactly 8 spaces (`      - key: ...` for the item
    line), every other line inside a key's block, and a `with:` a block of keys at exactly
    10 spaces. Flow style (`- {...}`, `with: {...}`) and any other layout are refused."""
    line = off_layout(step, 8)
    if line is not None:
        return f"line {line!r} is not a key at 8 spaces or inside one"
    keys = block_keys(step, 8)
    if "with" in keys:
        value, _, children = keys["with"].partition("\n")
        if value:
            return f"`with: {value}` is not a block"
        line = off_layout(children, 10)
        if line is not None:
            return f"`with:` line {line!r} is not a key at 10 spaces or inside one"
    return None


# A value a record step may take as a variable: an input of the trigger, set at dispatch.
INPUT_VALUE = re.compile(r"\$\{\{ inputs\.[A-Za-z_][\w-]* \}\}")
# The command words a record step's script may run (#1675): exactly those the record step of
# ci.yml runs today, shell builtins and `git rev-parse`, which reads the repository and runs no
# file of the checkout. Any other command word fails, so the rule is an allowlist.
RECORD_COMMANDS = frozenset({"echo", "exit", "[", "git rev-parse"})
# Shell operators record_command_words reads, longest first.
SHELL_OPERATORS = (";;", "&&", "||", ">>", ";", "&", "|", "(", ")", ">", "<", "\n")
# The parameter expansions shell_tokens reads: `$name` and `${name}`, nothing else (#1675).
# Any other form after `$` (`${x@P}`, `${s:x}`, `$[x]`, `$'...'`, `$1`) fails closed: some
# evaluate a value again, which can run a command substitution the reader saw as data.
PLAIN_EXPANSION = re.compile(r"\$(?:[A-Za-z_][A-Za-z0-9_]*|\{[A-Za-z_][A-Za-z0-9_]*\})")
# The one file a record script may write, by redirection (#1675): the step summary.
RECORD_REDIRECT = '"$GITHUB_STEP_SUMMARY"'


# The operators a record script's `[` may take (#1675): those of `[ -n X ]`, `[ -z X ]`,
# `[ X = Y ]`, `[ X != Y ]`, and `!` before any of them or `[ X ]`. Any other word beginning
# with `-` fails: `-v NAME[SUB]` evaluates SUB as an array subscript, which can run a command.
BRACKET_OPERATORS = frozenset({"-n", "-z", "=", "!=", "!"})
# An operand of `[`: a plain word without quotes, expansions, or glob characters, or one
# double-quoted word, whose expansions shell_tokens has read. An unquoted expansion is refused,
# since word splitting could turn its value into operators.
BRACKET_OPERAND = re.compile(r'[A-Za-z0-9_./:@%+,]+|"(?:[^"\\]|\\.)*"')


class UnreadableScript(ValueError):
    """A record script in a form record_command_words does not read: the check fails closed."""


def bracket_arguments(arguments):
    """Raise UnreadableScript unless the word tokens `arguments` after a `[` command word are
    one of the forms BRACKET_OPERATORS names, each operand a BRACKET_OPERAND, and end in `]`.
    Each operator is read in a fixed place, so no operand's value can act as one (#1675)."""
    raws = [raw for _, _, raw, _ in arguments]
    if not raws or raws[-1] != "]":
        raise UnreadableScript("a `[` without a closing `]` as its last word")
    for _, value, _, _ in arguments[:-1]:
        if value.startswith("-") and value not in BRACKET_OPERATORS:
            raise UnreadableScript(f"the `[` operator `{value}`, not one of -n, -z, =, != "
                                   f"and !")
    form = raws[1:-1] if raws[:1] == ["!"] else raws[:-1]
    if len(form) == 2 and form[0] in ("-n", "-z"):
        operands = form[1:]
    elif len(form) == 3 and form[1] in ("=", "!="):
        operands = form[::2]
    elif len(form) == 1:
        operands = form
    else:
        raise UnreadableScript(f"the `[` arguments `{' '.join(raws[:-1])}`, not `X`, `-n X`, "
                               f"`-z X`, `X = Y` or `X != Y`, after an optional `!`")
    for operand in operands:
        if operand in BRACKET_OPERATORS or not BRACKET_OPERAND.fullmatch(operand):
            raise UnreadableScript(f"the `[` operand `{operand}`, not a plain word or a "
                                   f"double-quoted one")


def shell_tokens(script, start=0, nested=False):
    """(tokens, end) of the shell `script` from `start`: each token ("op", text) or ("word",
    value, raw, subs), where value is the word without its quotes and subs the scripts of its
    command substitutions. In a substitution (`nested`), it stops after the closing `)`.
    Raises UnreadableScript on a backtick, `$((`, a `$` outside single quotes not followed by
    `(`, a name, or `{name}` (PLAIN_EXPANSION), a here-document, a process substitution, or an
    unclosed quote or substitution."""
    tokens, i, depth, word = [], start, 0, None

    def expansion(at):
        match = PLAIN_EXPANSION.match(script, at)
        if match is None:
            raise UnreadableScript(f"the expansion `{script[at:at + 3]}...`, not `$(`, "
                                   f"`$name` or `${{name}}`")
        return match.end()

    def end_word():
        nonlocal word
        if word is not None:
            tokens.append(("word", word[0], word[1], word[2]))
            word = None

    def substitution(at):
        if script.startswith("$((", at):
            raise UnreadableScript("an arithmetic expansion `$((`")
        end = shell_tokens(script, at + 2, nested=True)[1]
        return script[at + 2:end - 1], end

    while i < len(script):
        char = script[i]
        if char in " \t":
            end_word()
            i += 1
            continue
        if char == "#" and word is None:
            i = len(script) if script.find("\n", i) < 0 else script.find("\n", i)
            continue
        if char == "`":
            raise UnreadableScript("a backtick substitution")
        op = next((op for op in SHELL_OPERATORS if script.startswith(op, i)), None)
        if op is not None:
            if script.startswith(("<<", "<(", ">("), i):
                raise UnreadableScript(f"`{script[i:i + 2]}`, a here-document or process "
                                       f"substitution")
            end_word()
            if nested and op == ")" and depth == 0:
                return tokens, i + 1
            depth += {"(": 1, ")": -1}.get(op, 0)
            tokens.append(("op", op))
            i += len(op)
            continue
        word = word if word is not None else ["", "", []]
        if char == "\\":
            if i + 1 >= len(script):
                raise UnreadableScript("a trailing backslash")
            word[0] += script[i + 1]
            word[1] += script[i:i + 2]
            i += 2
        elif char == "'":
            close = script.find("'", i + 1)
            if close < 0:
                raise UnreadableScript("an unclosed single quote")
            word[0] += script[i + 1:close]
            word[1] += script[i:close + 1]
            i = close + 1
        elif char == '"':
            j = i + 1
            while True:
                if j >= len(script):
                    raise UnreadableScript("an unclosed double quote")
                if script[j] == '"':
                    break
                if script[j] == "`":
                    raise UnreadableScript("a backtick substitution")
                if script.startswith("$(", j):
                    sub, end = substitution(j)
                    word[2].append(sub)
                    word[0] += script[j:end]
                    j = end
                    continue
                if script[j] == "$":
                    end = expansion(j)
                    word[0] += script[j:end]
                    j = end
                    continue
                step = 2 if script[j] == "\\" else 1
                word[0] += script[j:j + step]
                j += step
            word[1] += script[i:j + 1]
            i = j + 1
        elif script.startswith("$(", i):
            sub, end = substitution(i)
            word[2].append(sub)
            word[0] += script[i:end]
            word[1] += script[i:end]
            i = end
        elif char == "$":
            end = expansion(i)
            word[0] += script[i:end]
            word[1] += script[i:end]
            i = end
        else:
            word[0] += char
            word[1] += char
            i += 1
    if nested:
        raise UnreadableScript("an unclosed `$(`")
    end_word()
    return tokens, i


def record_command_words(script):
    """The command words the shell `script` runs, those in its command substitutions too, with
    `git` named with its subcommand (`git rev-parse`). It reads only the forms a record step
    needs: commands joined by newlines, `;`, `&&` and `||`; `if ... then ... fi`; `case ... in
    <pattern>) ... ;; esac`; `!`; a `{ ... }` group; `>` and `>>` to RECORD_REDIRECT only; a
    `[` whose arguments bracket_arguments allows; and an assignment to a lowercase name, alone.
    Raises UnreadableScript on any other form, such as
    a pipe, a subshell, a function, `<`, a redirection to another file, or an assignment before
    a command, so the check fails closed."""
    tokens = shell_tokens(script)[0]
    words, stack, command, i = set(), [], True, 0

    def word_at(index):
        if index < len(tokens) and tokens[index][0] == "word":
            for sub in tokens[index][3]:
                words.update(record_command_words(sub))
            return tokens[index]
        return None

    while i < len(tokens):
        token = tokens[i]
        if stack and stack[-1] == "pattern":
            if token == ("op", "\n"):
                i += 1
            elif token[0] == "word" and token[2] == "esac":
                stack.pop()
                command, i = False, i + 1
            else:
                while word_at(i) is not None and tokens[i + 1:i + 2] == [("op", "|")]:
                    i += 2
                if word_at(i) is None or tokens[i + 1:i + 2] != [("op", ")")]:
                    raise UnreadableScript("a case pattern it cannot read")
                stack[-1] = "body"
                command, i = True, i + 2
            continue
        if token[0] == "op":
            if token[1] in ("\n", ";", "&&", "||"):
                command = True
            elif token[1] == ";;" and stack and stack[-1] == "body":
                stack[-1], command = "pattern", True
            elif token[1] in (">", ">>") and (word_at(i + 1) or ("",) * 3)[2] == RECORD_REDIRECT:
                i += 1
            else:
                raise UnreadableScript(f"the operator {token[1]!r} there")
            i += 1
            continue
        _, value, raw, _ = word_at(i)
        top = stack[-1] if stack else None
        if not command:
            pass
        elif raw in ("!", "if", "{"):
            stack += [] if raw == "!" else [raw]
        elif (raw, top) in (("then", "if"), ("fi", "then"), ("}", "{")):
            stack.pop()
            stack += ["then"] if raw == "then" else []
            command = raw == "then"
        elif raw == "case":
            if word_at(i + 1) is None or (word_at(i + 2) or ("",) * 3)[2] != "in":
                raise UnreadableScript("a `case` without `<word> in`")
            stack.append("pattern")
            i += 2
        elif raw in ("then", "fi", "}", "esac", "in"):
            raise UnreadableScript(f"`{raw}` out of place")
        elif re.match(r"[A-Za-z_]\w*=", raw):
            name = raw.partition("=")[0]
            if not re.fullmatch(r"[a-z][a-z0-9_]*", name):
                raise UnreadableScript(f"an assignment to {name}, not a lowercase name")
            if word_at(i + 1) is not None:
                raise UnreadableScript(f"an assignment to {name} before a command")
        elif value == "[":
            words.add(value)
            end = i + 1
            while word_at(end) is not None:
                end += 1
            bracket_arguments(tokens[i + 1:end])
            command, i = False, end
            continue
        else:
            subcommand = word_at(i + 1) if value == "git" else None
            words.add(f"git {subcommand[1]}" if subcommand else value)
            command = False
        i += 1
    if stack:
        raise UnreadableScript(f"an unclosed `{stack[-1]}`")
    return words


def record_order_problems(text, job_id, record):
    """What lets checked-out code run before or in step `record` of job `job_id` of the workflow
    `text`; empty when nothing does (#1244, #1675). A workflow- or job-level `env` or `defaults`
    reaches every step, the record's included (`BASH_ENV`, `PATH`, a shell that runs a file), so
    neither may be set at all; a step before the record runs no script and only third-party
    actions pinned by commit, none given a `script` input to run; and the record step sets no
    shell or directory, takes only the trigger's inputs as variables, and runs a literal-block
    script of only the command words of RECORD_COMMANDS. Each part fails closed: a line of
    `steps:` before its first item, a step up to and including the record not in the canonical
    layout (step_layout_problem), a second step with the record's name, and a script that
    record_command_words cannot read are refused."""
    job = workflow_jobs(text).get(job_id)
    if job is None:
        return [f"no job {job_id}"]
    steps = job_steps(job)
    names = [name for name, _ in steps]
    if record not in names:
        return [f"job {job_id} has no step {record!r}"]
    problems = []
    if names.count(record) != 1:
        problems.append(f"job {job_id} has {names.count(record)} steps named {record!r}")
    preamble = STEP_ITEM.split(steps_body(job))[0]
    for line in preamble.splitlines():
        if line.strip() and not line.strip().startswith("#"):
            problems.append(f"job {job_id} has line {line.strip()!r} in `steps:` before its "
                            f"first step, which this check cannot read")
    for key in ("env", "defaults"):
        if key in block_keys(text[:text.index("\njobs:\n") + 1], 0):
            problems.append(f"the workflow sets `{key}`, which reaches {record!r}")
        if key in block_keys(job, 4):
            problems.append(f"job {job_id} sets `{key}`, which reaches {record!r}")
    for name, step in steps[:names.index(record) + 1]:
        layout = step_layout_problem(step)
        if layout is not None:
            problems.append(f"step {name!r} is not in the canonical layout this check reads, "
                            f"at or before {record!r}: {layout}")
    for name, step in steps[:names.index(record)]:
        keys = block_keys(step, 8)
        if "run" in keys:
            problems.append(f"step {name!r} runs a script before {record!r}")
        action = keys.get("uses", "").split(" #")[0].strip()
        if "uses" in keys and not PINNED_ACTION.fullmatch(action):
            problems.append(f"step {name!r} uses {action!r}, not a third-party action pinned "
                            f"by commit, before {record!r}")
        if "script" in block_keys(keys.get("with", ""), 10):
            problems.append(f"step {name!r} gives its action a script to run before {record!r}")
    keys = block_keys(steps[names.index(record)][1], 8)
    for key in ("shell", "working-directory", "uses"):
        if key in keys:
            problems.append(f"step {record!r} sets `{key}`")
    for line in keys.get("env", "").splitlines():
        variable = re.fullmatch(r"\s*([A-Za-z_]\w*):\s*(.*?)\s*", line)
        if variable and not INPUT_VALUE.fullmatch(variable.group(2)):
            problems.append(f"step {record!r} sets {variable.group(1)} to "
                            f"{variable.group(2)!r}, not an input of the trigger")
    if "${{" in keys.get("run", ""):
        problems.append(f"step {record!r} interpolates an expression into its script")
    value, _, script = keys.get("run", "").partition("\n")
    unreadable = f"step {record!r} has a script this check cannot read"
    if "run" in keys and value not in ("|", "|-"):
        problems.append(f"{unreadable}: `run: {value}` is not a literal block")
        return problems
    try:
        words = record_command_words(script)
    except UnreadableScript as error:
        problems.append(f"{unreadable}: {error}")
        return problems
    for word in sorted(words - RECORD_COMMANDS):
        problems.append(f"step {record!r} runs {word!r}, not a command word of RECORD_COMMANDS")
    return problems


@unittest.skipUnless(WORKFLOW.exists(), "project has no .github/workflows/ci.yml")
@unittest.skipIf(shutil.which("bash") is None or shutil.which("git") is None,
                 "bash and git are required to run the CI step")
class MergeCheckDispatchTest(unittest.TestCase):
    """#1621: dispatched with `pr` (scripts/verify_merge.py), the gate checks out the PR's merge
    ref, fails when it is not the merge the script expected, and records the head and base it
    tested in the run's summary. A dispatch has no base to diff, so the tier and skip rules fail
    closed: the slow tier and the whole policy suite run."""

    def gate(self):
        return workflow_jobs(WORKFLOW.read_text())["quality-gate"]

    def test_a_dispatch_takes_the_pr_and_the_expected_merge(self):
        text = WORKFLOW.read_text()
        triggers = text[text.index("\non:\n"):text.index("\nconcurrency:\n")]
        self.assertIn("\n  workflow_dispatch:\n    inputs:\n", triggers)
        dispatch = triggers[triggers.index("  workflow_dispatch:"):]
        for name in ("pr", "merge_sha"):
            with self.subTest(input=name):
                block = re.search(rf"^      {name}:\n((?:        .*\n)+)", dispatch, re.MULTILINE)
                self.assertIsNotNone(block, f"no `{name}` input")
                self.assertIn("        required: false\n", block.group(1))
                self.assertIn("        type: string\n", block.group(1))
        # The push filter keeps `branches` as its only key (OneGatePerCommitTest).
        self.assertEqual(push_keys(text), ["branches"])

    def test_only_a_dispatch_with_pr_checks_out_the_merge_ref(self):
        checkout = job_step(self.gate(), "Checkout Code")
        self.assertIn(MERGE_REF, checkout)
        self.assertIn("fetch-depth: 0", checkout)

    def test_the_record_step_runs_before_any_checked_out_code(self):
        # Checked-out code can write $GITHUB_PATH or $GITHUB_ENV, and so the shell or the
        # variables of every later step (#1244): only the checkout and pinned third-party
        # actions, none of which runs the checkout's files, come before the record.
        self.assertEqual(record_order_problems(WORKFLOW.read_text(), "quality-gate", MERGE_STEP),
                         [])
        self.assertEqual(job_steps(self.gate())[0][0], "Checkout Code")
        step = job_step(self.gate(), MERGE_STEP)
        self.assertIn("if: github.event_name == 'workflow_dispatch' && inputs.pr != ''", step)
        # The inputs reach the script as data, never interpolated into it.
        self.assertIn("PR: ${{ inputs.pr }}", step)
        self.assertIn("MERGE_SHA: ${{ inputs.merge_sha }}", step)
        self.assertNotIn("${{", step_script(MERGE_STEP))

    def test_a_dispatch_with_pr_is_named_from_its_inputs_and_every_other_run_by_default(self):
        # GitHub sets the run name from the inputs at dispatch, before any job runs, so no
        # checked-out code can change it; scripts/agent_merge.py takes a run's record only for
        # the PR and merge its name gives (#1244; test_agent_merge.py keeps its format equal).
        # An empty name keeps GitHub's default: the commit message of a push, the title of a
        # pull request.
        text = WORKFLOW.read_text()
        self.assertIn(f"\n{MERGE_RUN_NAME}\n", text)
        self.assertLess(text.index(f"\n{MERGE_RUN_NAME}\n"), text.index("\non:\n"))
        self.assertEqual(text.count("\nrun-name:"), 1)

    @unittest.skipIf(importlib.util.find_spec("yaml") is None, "PyYAML is not installed")
    def test_the_run_name_reaches_github_whole(self):
        import yaml
        expression = MERGE_RUN_NAME.split(": ", 1)[1].strip('"')
        self.assertEqual(yaml.safe_load(WORKFLOW.read_text())["run-name"], expression)

    def test_dispatches_of_one_pr_share_a_group_apart_from_pushes_and_prs(self):
        # A dispatch runs on the default branch: in the group of its pushes, a queued dispatch
        # would cancel a queued push run of main, or the reverse.
        text = WORKFLOW.read_text()
        self.assertIn(MERGE_GROUP, text)
        self.assertIn("  cancel-in-progress: ${{ github.event_name == 'pull_request' || "
                      "startsWith(github.ref, 'refs/heads/feat/sprint-') }}", text)

    def record(self, pr="12", expected="merge", merge=True):
        """Run the record step on a scratch repository whose HEAD is the merge of a head
        commit into a base that moved on (or a plain commit when not `merge`); `expected` is
        `merge`, `none` (no merge_sha given) or `other`. (exit code, output, summary, shas)."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            env = clean_environment()

            def git(*args):
                return subprocess.run(["git", *args], cwd=root, env=env, check=True,
                                      capture_output=True, text=True).stdout.strip()

            git("init", "-q", "-b", "base")
            git("commit", "-q", "--allow-empty", "-m", "fork point")
            git("switch", "-q", "-c", "head")
            git("commit", "-q", "--allow-empty", "-m", "head")
            head = git("rev-parse", "HEAD")
            git("switch", "-q", "base")
            git("commit", "-q", "--allow-empty", "-m", "base tip")
            base = git("rev-parse", "HEAD")
            if merge:
                git("merge", "-q", "--no-ff", "-m", "merge", "head")
            tested = git("rev-parse", "HEAD")
            summary = root / "summary.md"
            summary.write_text("")
            env.update(PR=pr, GITHUB_STEP_SUMMARY=str(summary),
                       MERGE_SHA={"merge": tested, "none": "", "other": "d" * 40}[expected])
            result = subprocess.run(["bash", "-eo", "pipefail", "-c", step_script(MERGE_STEP)],
                                    cwd=root, env=env, capture_output=True, text=True,
                                    timeout=60, check=False)
            return (result.returncode, result.stdout + result.stderr, summary.read_text(),
                    {"head": head, "base": base, "merge": tested})

    def test_the_summary_records_the_merge_head_and_base_it_tested(self):
        for expected in ("merge", "none"):
            with self.subTest(expected=expected):
                code, output, summary, shas = self.record(expected=expected)
                self.assertEqual(code, 0, output)
                self.assertIn("PR #12", summary)
                for sha in shas.values():
                    self.assertIn(sha, summary)
                self.assertIn(f"head {shas['head']}", output)
                self.assertIn(f"base {shas['base']}", output)

    def test_another_merge_than_the_expected_one_fails_naming_both(self):
        code, output, summary, shas = self.record(expected="other")
        self.assertEqual(code, 1, output)
        self.assertIn("::error::", output)
        self.assertIn(shas["merge"], output)
        self.assertIn("d" * 40, output)
        self.assertEqual(summary, "")

    def test_a_ref_that_is_no_merge_commit_fails(self):
        code, output, _, _ = self.record(merge=False, expected="none")
        self.assertEqual(code, 1, output)
        self.assertIn("not a merge commit", output)

    def test_a_pr_that_is_not_a_number_fails(self):
        for pr in ("", "12a", "1/head", "-1"):
            with self.subTest(pr=pr):
                code, output, _, _ = self.record(pr=pr)
                self.assertEqual(code, 1, output)
                self.assertIn("pull request number", output)

    def test_a_dispatch_runs_the_slow_tier_and_the_whole_policy_suite(self):
        # A dispatch's event carries neither a pull_request base nor a push's before-commit,
        # so BASE is empty, and its ref is the default branch: both rules fail closed.
        with tempfile.TemporaryDirectory() as tmp:
            github_env = Path(tmp) / "github_env"
            github_env.write_text("")
            env = clean_environment()
            env.update(EVENT_NAME="workflow_dispatch", EVENT_REF="refs/heads/main", BASE="",
                       GITHUB_ENV=str(github_env),
                       SLOW_TIER_PATHS=".agents/policy/ .github/workflows/")
            result = subprocess.run(["bash", "-eo", "pipefail", "-c",
                                     step_script("Choose the Test Tier")],
                                    cwd=tmp, env=env, capture_output=True, text=True,
                                    timeout=60, check=False)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(github_env.read_text(), "TEST_TIER=slow\n")
            self.assertIn("Test tier: slow, for a workflow_dispatch run", result.stdout)
        runner = PolicySuiteSkipTest("run_gate")
        for config in ({}, {"policy_skip_paths": ["src/*"]}):
            with self.subTest(config=config):
                gate = runner.run_gate(["src/app.py"], config, event="workflow_dispatch",
                                       base="none", ref="refs/heads/main")
                self.assertTrue(gate["policy"], gate["output"])
                self.assertIn("AGENT_POLICY_TESTS_RAN=1\n", gate["env"])


RECORD_FIXTURE = textwrap.dedent("""\
    name: Fixture
    on: workflow_dispatch
    jobs:
      gate:
        runs-on: ubuntu-latest
        steps:
          - name: Checkout Code
            uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1
          - name: Record
            env:
              PR: ${{ inputs.pr }}
            run: |
              echo "::notice::Merge check of PR #$PR."
          - name: Tests
            run: bash scripts/test.sh
    """)


class RecordOrderTest(unittest.TestCase):
    """#1675, AC2: record_order_problems fails a fixture workflow on each way checked-out code
    can run before, or in, the step that writes a record a merge gate trusts: a step before it
    that runs a script or an unpinned or local action, and a workflow- or job-level `env` or
    `defaults` (the shell, `BASH_ENV`), or the record step's own shell, directory, variables, or
    script. WorkflowRecordsTest holds the real workflows to the same function."""

    def problems(self, before, insert):
        self.assertIn(before, RECORD_FIXTURE)
        return record_order_problems(RECORD_FIXTURE.replace(before, insert + before, 1), "gate",
                                     "Record")

    def test_the_fixture_runs_checked_out_code_only_after_the_record(self):
        self.assertEqual(record_order_problems(RECORD_FIXTURE, "gate", "Record"), [])

    def test_a_step_before_the_record_that_runs_a_script_or_an_unpinned_action_fails(self):
        for step in ("      - name: Tools\n        run: bash scripts/ci_tools.sh\n",
                     "      - name: Tools\n        shell: bash\n        run: true\n",
                     "      - name: Setup\n        uses: ./.github/actions/project-setup\n",
                     "      - name: Python\n        uses: actions/setup-python@v6\n",
                     "      - name: Image\n        uses: docker://alpine:3\n",
                     # A step whose first key is not `name:` is a step of its own (#1675).
                     "      - run: bash scripts/ci_tools.sh\n",
                     "      - uses: ./.github/actions/x\n        name: Setup\n",
                     # A pinned action given code to run runs it, files of the checkout too.
                     "      - name: Script\n"
                     "        uses: actions/github-script@ed597411d8f924073f98dfc5c65a23a2325f34cd\n"
                     "        with:\n          script: require('./scripts/x.js')\n"):
            with self.subTest(step=step):
                self.assertNotEqual(self.problems("      - name: Record\n", step), [])

    def test_a_pinned_action_with_other_inputs_passes(self):
        step = ("      - name: Python\n"
                "        uses: actions/setup-python@a26af69be951a213d495a4c3e4e4022e16d87065\n"
                "        with:\n          python-version: '3.12'\n")
        self.assertEqual(self.problems("      - name: Record\n", step), [])

    def test_a_step_at_or_before_the_record_in_another_layout_fails_closed(self):
        # Valid YAML the line reader cannot read in the canonical layout is refused, never
        # read as no key at all, so no layout gets a script or action past the check (#1675).
        pinned = "        uses: actions/github-script@ed597411d8f924073f98dfc5c65a23a2325f34cd\n"
        cases = {"      -   run: bash scripts/ci_tools.sh\n": "run: bash scripts/ci_tools.sh",
                 "      - {uses: ./x}\n": "{uses: ./x}",
                 "      - name: Tools\n        \"run\": bash scripts/ci_tools.sh\n": "Tools",
                 ("      - name: Script\n" + pinned
                  + "        with:\n            script: require('./scripts/x.js')\n"): "Script",
                 ("      - name: Script\n" + pinned
                  + "        with: {script: \"require('./scripts/x.js')\"}\n"): "Script"}
        for step, name in cases.items():
            with self.subTest(step=step):
                problems = self.problems("      - name: Record\n", step)
                self.assertTrue(any(f"step {name!r}" in problem and "canonical layout" in problem
                                    for problem in problems), problems)
        # The record step itself is held to the layout too.
        problems = self.problems("        env:\n", "        \"shell\": bash\n")
        self.assertTrue(any("step 'Record'" in problem and "canonical layout" in problem
                            for problem in problems), problems)

    def test_a_bare_dash_step_or_a_line_before_the_first_step_fails_closed(self):
        # A bare `-` with its keys on the next lines is a step of its own, and any line of
        # `steps:` before the first item that is neither blank nor a comment is refused, so no
        # step is dropped unread (#1675).
        for before in ("      - name: Checkout Code\n", "      - name: Record\n"):
            with self.subTest(before=before):
                problems = self.problems(before, "      -\n        run: bash scripts/x.sh\n")
                self.assertTrue(any("canonical layout" in problem for problem in problems),
                                problems)
        problems = self.problems("      - name: Checkout Code\n", "        run: bash scripts/x.sh\n")
        self.assertTrue(any("before its first step" in problem for problem in problems), problems)
        self.assertEqual(self.problems("      - name: Checkout Code\n", "\n      # A comment.\n"),
                         [])

    def test_every_step_item_is_a_step_of_its_own_whatever_its_first_key(self):
        # job_steps splits on each `- ` item of `steps:`, so no step is read as part of the
        # one above it, here or in WorkflowRecordsTest (#1675).
        job = workflow_jobs(RECORD_FIXTURE.replace(
            "      - name: Record\n",
            "      - run: echo one\n      - uses: ./x\n        name: Local\n      - name: Record\n",
            1))["gate"]
        steps = job_steps(job)
        self.assertEqual([name for name, _ in steps],
                         ["Checkout Code", "run: echo one", "Local", "Record", "Tests"])
        self.assertEqual(steps[1][1], "        run: echo one\n")
        self.assertEqual(block_keys(steps[2][1], 8)["uses"], "./x\n")

    def test_a_workflow_env_or_defaults_fails(self):
        for block in ("env:\n  BASH_ENV: scripts/env.sh\n",
                      "env:\n  PATH: ./bin:/usr/bin\n",
                      "defaults:\n  run:\n    shell: bash scripts/shell.sh {0}\n",
                      "defaults:\n  run:\n    working-directory: scripts\n"):
            with self.subTest(block=block):
                problems = self.problems("jobs:\n", block)
                self.assertEqual(len(problems), 1, problems)
                self.assertIn(f"the workflow sets `{block.split(':')[0]}`", problems[0])

    def test_a_job_env_or_defaults_fails(self):
        for block in ("    env:\n      BASH_ENV: scripts/env.sh\n",
                      "    defaults:\n      run:\n        shell: bash scripts/shell.sh {0}\n",
                      "    defaults:\n      run:\n        working-directory: scripts\n"):
            with self.subTest(block=block):
                problems = self.problems("    steps:\n", block)
                self.assertEqual(len(problems), 1, problems)
                self.assertIn(f"job gate sets `{block.split(':')[0].strip()}`", problems[0])

    def test_the_record_steps_own_shell_directory_variables_or_script_fail(self):
        cases = (("        env:\n", "        shell: bash scripts/shell.sh {0}\n"),
                 ("        env:\n", "        working-directory: scripts\n"),
                 ("        run: |\n          echo", "          BASH_ENV: scripts/env.sh\n"),
                 ("        run: |\n          echo", "          PR: ${{ github.head_ref }}\n"),
                 ("          echo \"::notice", "          bash scripts/record.sh\n"),
                 ("          echo \"::notice", "          . ./record.sh\n"),
                 ("          echo \"::notice", "          python3 record.py\n"),
                 ("          echo \"::notice", "          echo ${{ inputs.pr }}\n"))
        for before, insert in cases:
            with self.subTest(insert=insert):
                self.assertNotEqual(self.problems(before, insert), [])

    def test_a_duplicate_record_step_name_fails(self):
        # GitHub allows two steps with one name: the first is the one checked, and the job
        # fails closed on the duplicate (#1675).
        for insert in ("      - name: Record\n        run: bash scripts/x.sh\n",
                       "      - name: Record\n        run: echo one\n"):
            with self.subTest(insert=insert):
                problems = self.problems("      - name: Record\n", insert)
                self.assertIn("job gate has 2 steps named 'Record'", problems)
        problems = self.problems("      - name: Tests\n", "      - name: Record\n        run: echo two\n")
        self.assertIn("job gate has 2 steps named 'Record'", problems)

    def test_the_record_script_runs_only_allowlisted_command_words(self):
        # An allowlist, not a denylist of shells (#1675): any other command word fails, named.
        cases = {"          node record.js\n": "node", "          make record\n": "make",
                 "          perl x.pl\n": "perl", "          npm test\n": "npm",
                 "          bash scripts/record.sh\n": "bash", "          . ./record.sh\n": ".",
                 "          git status\n": "git status",
                 "          echo \"$(node x.js)\"\n": "node",
                 "          x=$(./record)\n": "./record",
                 "          \"node\" x.js\n": "node",
                 "          if true; then echo; fi\n": "true",
                 "          $RUN x\n": "$RUN"}
        for insert, word in cases.items():
            with self.subTest(insert=insert):
                problems = self.problems("          echo \"::notice", insert)
                self.assertIn(f"step 'Record' runs {word!r}, not a command word of "
                              f"RECORD_COMMANDS", problems)

    def test_a_record_script_this_check_cannot_read_fails_closed(self):
        for insert in ("          echo `node x.js`\n", "          cat <<EOF\n",
                       "          PATH=./bin git rev-parse HEAD\n", "          PATH=./bin\n",
                       "          f() { node x.js; }\n", "          echo 'open\n",
                       "          echo $((1 + 1))\n", "          echo <(node x)\n",
                       "          if [ -n \"$PR\" ]; then\n"):
            with self.subTest(insert=insert):
                problems = self.problems("          echo \"::notice", insert)
                self.assertTrue(any(problem.startswith("step 'Record' has a script this check "
                                                       "cannot read") or "RECORD_COMMANDS" in problem
                                    for problem in problems), problems)
        # Only a literal block is read as the script.
        for scalar in (">", "echo one"):
            with self.subTest(scalar=scalar):
                text = RECORD_FIXTURE.replace("run: |\n", f"run: {scalar}\n", 1)
                self.assertIn("step 'Record' has a script this check cannot read: `run: "
                              f"{scalar}` is not a literal block",
                              record_order_problems(text, "gate", "Record"))

    def assert_unreadable(self, insert):
        problems = self.problems("          echo \"::notice", insert)
        self.assertTrue(any(problem.startswith("step 'Record' has a script this check cannot "
                                               "read: ") for problem in problems), problems)

    def test_an_expansion_other_than_a_plain_name_or_a_substitution_fails_closed(self):
        # A value the reader takes as data can run a command through an expansion that
        # evaluates it again: `${x@P}` as a prompt string, `${s:x}` and `$[x]` as arithmetic
        # with an array subscript. So `$` is read only before `(`, a name, or `{name}` (#1675).
        for insert in ("          x='$(bash scripts/x.sh)'\n          echo \"${x@P}\"\n",
                       "          x='a[$(bash scripts/x.sh)]'\n          echo \"${s:x}\"\n",
                       "          x='a[$(bash scripts/x.sh)]'\n          echo $[x]\n",
                       "          echo \"${x/a/b}\"\n", "          echo ${!x}\n",
                       "          echo ${a[i]}\n", "          echo \"${x}y${z\"\n",
                       "          echo $'\\x41'\n", "          echo $\"x\"\n",
                       "          echo $1\n", "          echo \"$@\"\n", "          echo $$\n",
                       "          echo \"cost $ 5\"\n", "          echo \"$((1))\"\n",
                       "          echo \"$(echo ${x@P})\"\n"):
            with self.subTest(insert=insert):
                self.assert_unreadable(insert)
        # A plain name, `{name}`, a substitution, and `$` in single quotes or escaped are read.
        self.assertEqual(self.problems("          echo \"::notice", "          echo \"$x ${x_1}"
                                       " $(git rev-parse HEAD)\" '${x@P}' \\$1 \"\\$[x]\"\n"),
                         [])

    def test_a_redirection_other_than_to_the_step_summary_fails_closed(self):
        # The record script writes only "$GITHUB_STEP_SUMMARY": a write to `.git/config` could
        # give git a command to run, as `core.fsmonitor` does, before `git rev-parse` (#1675).
        for insert in ("          echo '[core]' >> .git/config\n", "          echo x > x\n",
                       "          echo x < x\n", "          echo x >> \"$GITHUB_ENV\"\n",
                       "          echo x > $GITHUB_STEP_SUMMARY\n",
                       "          echo x >> \"$GITHUB_STEP_SUMMARY\"x\n",
                       "          { echo x; } > \"$GITHUB_PATH\"\n"):
            with self.subTest(insert=insert):
                self.assert_unreadable(insert)
        for insert in ("          echo x >> \"$GITHUB_STEP_SUMMARY\"\n",
                       "          { echo x; } > \"$GITHUB_STEP_SUMMARY\"\n"):
            with self.subTest(insert=insert):
                self.assertEqual(self.problems("          echo \"::notice", insert), [])

    def test_the_arguments_of_a_test_bracket_are_an_allowlist(self):
        # `[ -v 'NAME[SUB]' ]` evaluates SUB as an array subscript, which runs a command
        # substitution the reader saw as data (#1675). So `[` takes only the operators -n, -z,
        # =, != and !, in fixed places, operands that are plain or double-quoted words, and
        # `]` as its last word; any other word beginning with `-` fails, named.
        cases = {"          [ -v 'HOME[$(bash scripts/x.sh)]' ]\n": "`-v`",
                 "          x='a[$(bash scripts/x.sh)]'\n          [ -v 'HOME[x]' ]\n": "`-v`",
                 "          [ -f x ]\n": "`-f`", "          [ \"$a\" -eq 1 ]\n": "`-eq`",
                 "          [ -n x -a -z y ]\n": "`-a`", "          [ x -o y ]\n": "`-o`",
                 "          [ \"-v\" HOME ]\n": "`-v`",
                 "          [ -n x\n": "without a closing `]`",
                 "          [ x ] y\n": "without a closing `]`",
                 "          x=-v\n          [ \"$x\" HOME ]\n": "`\"$x\" HOME`",
                 "          [ x = ]\n": "`x =`", "          [ -n $x ]\n": "`$x`",
                 "          [ -n 'x' ]\n": "`'x'`", "          [ -n x* ]\n": "`x*`"}
        for insert, name in cases.items():
            with self.subTest(insert=insert):
                problems = self.problems("          echo \"::notice", insert)
                self.assertTrue(any(problem.startswith("step 'Record' has a script this check "
                                                       "cannot read: ") and name in problem
                                    for problem in problems), problems)
        # The forms the record step of ci.yml uses, and the rest of the allowlist, pass.
        for insert in ("          if [ -n \"$PR\" ] && [ \"$PR\" != \"$x\" ]; then\n"
                       "            exit 1\n          fi\n",
                       "          [ -z \"$PR\" ] || [ \"$PR\" = 1 ]\n",
                       "          ! [ -n \"$(git rev-parse HEAD)\" ]\n",
                       "          [ ! -z \"$PR\" ] && [ ! \"$PR\" = x ] && [ \"$PR\" ]\n"):
            with self.subTest(insert=insert):
                self.assertEqual(self.problems("          echo \"::notice", insert), [])

    @unittest.skipUnless(WORKFLOW.exists(), "project has no .github/workflows/ci.yml")
    def test_the_allowlist_is_the_command_words_the_real_record_step_uses(self):
        steps = job_steps(workflow_jobs(WORKFLOW.read_text())["quality-gate"])
        step = steps[[name for name, _ in steps].index(MERGE_STEP)][1]
        script = block_keys(step, 8)["run"].partition("\n")[2]
        self.assertEqual(record_command_words(script), RECORD_COMMANDS)

    def test_a_missing_job_or_record_step_fails(self):
        self.assertEqual(record_order_problems(RECORD_FIXTURE, "other", "Record"), ["no job other"])
        self.assertEqual(record_order_problems(RECORD_FIXTURE, "gate", "Other"),
                         ["job gate has no step 'Other'"])


# Each job whose output a merge gate reads, by workflow file and job id, and the step that writes
# the record the gate trusts: gate `current` of scripts/agent_merge.py reads only the merge
# check notice of ci.yml's Universal Quality Gate (merge_record), and a run's name, which
# GitHub sets at dispatch. A gate that reads another job's annotations, summary, artifact, or
# check name as a record adds the job here (template ADR 0022, 2026-12-24 amendment).
TRUSTED_RECORDS = {("ci.yml", "quality-gate"): MERGE_STEP}
MERGE_CHECK_PREFIX = "Merge check of PR #"  # scripts/agent_merge.py MERGE_CHECK_PREFIX


@unittest.skipUnless(WORKFLOW.exists(), "project has no .github/workflows/ci.yml")
class WorkflowRecordsTest(unittest.TestCase):
    """#1675, AC2: in every job whose output a merge gate reads, no checked-out code runs before
    or in the step that writes the trusted record, and no other step writes that record."""

    def test_no_checked_out_code_runs_before_or_in_a_trusted_record(self):
        for (workflow, job), record in TRUSTED_RECORDS.items():
            with self.subTest(workflow=workflow, job=job):
                self.assertEqual(record_order_problems((WORKFLOWS / workflow).read_text(), job,
                                                       record), [])

    def test_the_prefix_is_the_merge_helpers(self):
        helper = WORKFLOWS.parents[1] / "scripts" / "agent_merge.py"
        if not helper.exists():
            self.skipTest("project has no scripts/agent_merge.py")
        self.assertIn(f'\nMERGE_CHECK_PREFIX = "{MERGE_CHECK_PREFIX}"\n', helper.read_text())

    def test_only_a_trusted_record_step_writes_a_merge_check(self):
        # Outside the jobs, only the run name may carry it; GitHub sets it at dispatch.
        for path in sorted(WORKFLOWS.glob("*.y*ml")):
            text = path.read_text()
            head, _, _ = text.partition("\njobs:\n")
            for line in head.splitlines():
                if MERGE_CHECK_PREFIX in line:
                    with self.subTest(workflow=path.name, line=line):
                        self.assertTrue(line.startswith("run-name: "), line)
            for job_id, job in (workflow_jobs(text).items() if "\njobs:\n" in text else ()):
                for name, step in job_steps(job):
                    if MERGE_CHECK_PREFIX in step:
                        with self.subTest(workflow=path.name, job=job_id, step=name):
                            self.assertEqual(TRUSTED_RECORDS.get((path.name, job_id)), name)

    def test_template_adrs_0014_and_0022_state_the_rule(self):
        # #1675, AC3: the amendments state the rule this class enforces.
        decisions = WORKFLOWS.parents[1] / ".agents" / "decisions"
        adr_0022 = (decisions / "0022-behind-cap-counts-merged-prs.md").read_text()
        self.assertIn("**Amended**: 2026-12-24 (issue #1675): a merge gate trusts only records "
                      "bound to their trigger's inputs and written before any checked-out code "
                      "runs", adr_0022)
        self.assertIn("`TRUSTED_RECORDS` in `.agents/policy/tests/test_ci_workflow.py`", adr_0022)
        adr_0014 = (decisions / "0014-verdict-provenance.md").read_text()
        self.assertIn("\n## Amendment: records from CI are bound and written first\n", adr_0014)
        self.assertIn("0022, amendment of 2026-12-24, states the rule", adr_0014)


# A block scalar header: `|` or `>`, its chomping and indentation indicators, a comment.
BLOCK_HEADER = re.compile(r"[|>][-+0-9]*(?:\s+#.*)?")
# The first `: ` (or a `:` ending the line) of a plain key, and the first ` #` of a comment.
KEY_COLON = re.compile(r":(?:[ \t]|$)")
COMMENT = re.compile(r"[ \t]#")


def closing_quote(text, start):
    """The index of the quote closing the scalar that opens at `start`, or None when it ends on
    a later line: `\\` escapes in double quotes, a doubled quote in single quotes."""
    quote, i = text[start], start + 1
    while i < len(text):
        if quote == '"' and text[i] == "\\":
            i += 2
            continue
        if text[i] == quote:
            if quote == "'" and text[i + 1:i + 2] == "'":
                i += 2
                continue
            return i
        i += 1
    return None


def open_quote(text):
    """The quote a shell-like word in the plain scalar `text` leaves open, or None: a `"` opens
    one outside a quote, a `'` only at the start of a word, so `Don't` and `"it's"` open none."""
    quote = None
    for i, char in enumerate(text):
        if quote is not None:
            if char == quote:
                quote = None
        elif char == '"' or (char == "'" and (i == 0 or not text[i - 1].isalnum())):
            quote = char
    return quote


def cut_by_comment(value):
    """Why the ` #` comment after the plain scalar `value` cuts what its author meant, or None:
    the text before it leaves an expression, a quote, or a parenthesis open."""
    match = COMMENT.search(value)
    if match is None:
        return None
    kept = value[:match.start()]
    if kept.count("${{") > kept.count("}}"):
        return "a ` #` comment cuts the plain scalar inside `${{ }}`: quote the value"
    if open_quote(kept) is not None or kept.count("(") != kept.count(")"):
        return "a ` #` comment cuts the plain scalar inside a quote or parenthesis: quote the value"
    return None


def yaml_scalar_problems(text):
    """(line, problem) for each line of the YAML `text` that GitHub would refuse or misread, with
    the standard library only (#1676): a tab in indentation, a plain scalar that holds `: ` or
    ends with `:`, and one a ` #` comment cuts inside an expression, a quote, or a parenthesis.
    Not a YAML parser: block scalar bodies, quoted and flow values, and comments are skipped,
    as plain scalars they are not. A ` #` outside `${{ }}`, a quote, or a parenthesis passes,
    as pinned version comments need: `name: Fix issue #12` passes though YAML reads only
    `Fix issue`, so a comment that silently shortens such a value is not caught."""
    problems = []
    block = None  # the indentation a block scalar's body must exceed
    quoted = None  # the quote of a quoted scalar still open from an earlier line
    for number, line in enumerate(text.splitlines(), start=1):
        stripped = line.lstrip(" \t")
        leading = line[:len(line) - len(stripped)]
        if quoted is not None:
            end = closing_quote(quoted + stripped, 0)
            if end is not None:
                quoted = None
            continue
        if block is not None:
            if not stripped or (len(line) - len(line.lstrip(" ")) > block):
                continue
            block = None
        if not stripped or stripped.startswith("#") or stripped in ("---", "..."):
            continue
        if "\t" in leading:
            problems.append((number, "a tab in indentation: indent with spaces"))
            continue
        rest, column = stripped, len(leading)
        dash = column  # the column of the last `- `, which an unkeyed block body must exceed
        while rest == "-" or rest.startswith(("- ", "-\t")):
            item = rest[1:].lstrip(" \t")
            dash = column
            column += len(rest) - len(item)
            rest = item
        value, keyed = rest, False
        if rest[:1] in ("'", '"'):
            end = closing_quote(rest, 0)
            if end is None:
                quoted = rest[0]
                continue
            if KEY_COLON.match(rest, end + 1):
                value, keyed = rest[end + 2:].strip(), True
            else:
                continue
        else:
            colon, comment = KEY_COLON.search(rest), COMMENT.search(rest)
            if colon and (comment is None or colon.start() < comment.start()):
                value, keyed = rest[colon.end():].strip(), True
        if not value or value.startswith("#") or value[0] in "[{&*!":
            continue
        if value[0] in ("'", '"'):
            if closing_quote(value, 0) is None:
                quoted = value[0]
            continue
        if BLOCK_HEADER.fullmatch(value):
            block = column if keyed else dash
            continue
        cut = cut_by_comment(value)
        if cut is not None:
            problems.append((number, cut))
            continue
        plain = value[:m.start()] if (m := COMMENT.search(value)) else value
        if keyed and KEY_COLON.search(plain.rstrip()):
            problems.append((number, "a plain scalar holds `: ` or ends with `:`: quote the value"))
    return problems


def yaml_file_problems(path, root):
    """`<path relative to root>:<line>: <problem>` for each problem of the YAML file `path`."""
    return [f"{path.relative_to(root)}:{number}: {problem}"
            for number, problem in yaml_scalar_problems(path.read_text())]


# Each sample as (name, text, what its author meant): None when YAML must refuse the text, else
# the document the author meant, which YAML does not read from it (#1676).
BROKEN_SCALARS = (
    ("a comment cuts an expression", "run-name: ${{ format('PR #{0}', inputs.pr) }}\n",
     {"run-name": "${{ format('PR #{0}', inputs.pr) }}"}),
    ("a comment cuts a quoted word", "name: echo 'a #b'\n", {"name": "echo 'a #b'"}),
    ("a colon in a plain value", "name: Gate 1: hygiene\n", None),
    ("a colon in a step's plain value", "steps:\n  - name: Gate 1: hygiene\n", None),
    ("a colon in an expression", "if: ${{ a == 'x: y' }}\n", None),
    ("a colon ending a plain value", "run: echo a:\n", None),
    ("a tab in indentation", "jobs:\n\tbuild: x\n", None),
    ("a tab after spaces", "jobs:\n  \tbuild: x\n", None),
    ("a tab before a block line", "run: |\n  a\n\tb\n", None),
    ("a colon after a block item", "- |\n  a\n- x: y: z\n", None),
)
# Each sample as (name, text, the document YAML reads from it): the check passes it.
SOUND_SCALARS = (
    ("a quoted expression", "run-name: \"${{ format('PR #{0}', inputs.pr) }}\"\n",
     {"run-name": "${{ format('PR #{0}', inputs.pr) }}"}),
    ("a comment after a plain value", "uses: a/b@c # v7.0.1\n", {"uses": "a/b@c"}),
    ("a comment after a closed expression", "if: ${{ a }} # b: c\n", {"if": "${{ a }}"}),
    ("a colon without a space", "run: echo http://x\n", {"run": "echo http://x"}),
    ("a hash without a space", "name: PR#1\n", {"name": "PR#1"}),
    ("a quoted colon", "name: 'Gate 1: hygiene'\n", {"name": "Gate 1: hygiene"}),
    ("a flow sequence", "branches: [main, 'feat/sprint-*']\n",
     {"branches": ["main", "feat/sprint-*"]}),
    ("a comment line", "# a: b: c #\nx: 1\n", {"x": 1}),
    ("a literal block", "run: |\n  echo a: b # c\n  x\tb\nenv: {}\n",
     {"run": "echo a: b # c\nx\tb\n", "env": {}}),
    ("a folded block in a step", "steps:\n  - if: >-\n      a: b\n    run: c\n",
     {"steps": [{"if": "a: b", "run": "c"}]}),
    ("a double-quoted value over two lines", "msg: \"a\n  b: c\"\n", {"msg": "a b: c"}),
    ("a sequence of plain words", "- a b\n- c # d\n", ["a b", "c"]),
    ("a plain value over two lines", "if: a ||\n  b\n", {"if": "a || b"}),
    ("a literal block as a nested item", "args:\n  - |\n    echo a: b: c\n",
     {"args": ["echo a: b: c\n"]}),
    ("a literal block as a top item", "- |\n  x: y: z\n", ["x: y: z\n"]),
    ("a folded block as an item", "steps:\n  - >-\n    a: b: c\n  - d\n",
     {"steps": ["a: b: c", "d"]}),
    ("a block under a key of an item", "- key: |\n    a: b: c\n  other: d\n",
     [{"key": "a: b: c\n", "other": "d"}]),
    ("an apostrophe in a plain word", "- name: Don't fail # note\n", [{"name": "Don't fail"}]),
    ("an apostrophe in a double-quoted word", "run: echo \"it's\" # note\n",
     {"run": "echo \"it's\""}),
)


def yaml_files():
    """Every workflow and every YAML file under components/, at any depth."""
    files = sorted(WORKFLOWS.glob("*.yml")) + sorted(WORKFLOWS.glob("*.yaml"))
    return files + sorted(path for pattern in ("components/**/*.yml", "components/**/*.yaml")
                          for path in ROOT.glob(pattern))


class WorkflowScalarTest(unittest.TestCase):
    """#1676, AC1: with the standard library only, a plain scalar that a ` #` cuts or that holds
    `: `, and a tab in indentation, fail naming the file and line; every current file passes."""

    def test_each_broken_sample_fails_and_each_sound_one_passes(self):
        for name, text, _ in BROKEN_SCALARS:
            with self.subTest(sample=name):
                self.assertNotEqual(yaml_scalar_problems(text), [])
        for name, text, _ in SOUND_SCALARS:
            with self.subTest(sample=name):
                self.assertEqual(yaml_scalar_problems(text), [])

    def test_a_problem_names_its_line(self):
        problems = yaml_scalar_problems("on: push\nname: Gate 1: hygiene\n")
        self.assertEqual([line for line, _ in problems], [2])

    def test_a_file_problem_names_the_file_and_line(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "w.yml"
            path.write_text("on: push\nrun-name: ${{ format('PR #{0}', inputs.pr) }}\n")
            problems = yaml_file_problems(path, Path(tmp))
        self.assertEqual(len(problems), 1)
        self.assertTrue(problems[0].startswith("w.yml:2: "), problems[0])

    def test_every_workflow_and_component_file_passes(self):
        files = yaml_files()
        if not files:
            self.skipTest("project has no workflows or component YAML files")
        for path in files:
            with self.subTest(file=str(path.relative_to(ROOT))):
                self.assertEqual(yaml_file_problems(path, ROOT), [])


@unittest.skipIf(importlib.util.find_spec("yaml") is None,
                 "PyYAML is not installed: the YAML round trip of #1676 did not run")
class WorkflowYamlRoundTripTest(unittest.TestCase):
    """#1676, AC2: with PyYAML, every file the standard-library check reads also loads, and the
    check agrees with PyYAML on every sample; without it, the skip names its reason."""

    def test_every_workflow_and_component_file_loads(self):
        import yaml
        files = yaml_files()
        if not files:
            self.skipTest("project has no workflows or component YAML files")
        for path in files:
            with self.subTest(file=str(path.relative_to(ROOT))):
                self.assertIsNotNone(yaml.safe_load(path.read_text()))

    def test_the_check_agrees_with_pyyaml_on_every_sample(self):
        import yaml
        for name, text, meant in BROKEN_SCALARS:
            with self.subTest(sample=name):
                self.assertNotEqual(yaml_scalar_problems(text), [])
                if meant is None:
                    with self.assertRaises(yaml.YAMLError):
                        yaml.safe_load(text)
                else:
                    self.assertNotEqual(yaml.safe_load(text), meant)
        for name, text, read in SOUND_SCALARS:
            with self.subTest(sample=name):
                self.assertEqual(yaml_scalar_problems(text), [])
                self.assertEqual(yaml.safe_load(text), read)


PYYAML_STEP = "Install PyYAML for the Policy Tests"
POLICY_STEPS = (("ci.yml", "quality-gate", "Gate 1b — Agent Policy & Skill Mirror"),
                ("template-ci.yml", "static", "Installed Policy Suite"))


@unittest.skipUnless(WORKFLOW.exists(), "project has no .github/workflows/ci.yml")
@unittest.skipIf(shutil.which("bash") is None, "bash is required to run the CI step")
class PyYamlInstallStepTest(unittest.TestCase):
    """#1676, AC3: each CI job that runs the policy suite installs PyYAML first, after ci.yml's
    trusted record, or fails naming it, so the YAML round trip never skips there."""

    def test_the_step_runs_before_each_policy_suite_and_after_the_record(self):
        for workflow, job, suite in POLICY_STEPS:
            if not (WORKFLOWS / workflow).exists():
                continue
            with self.subTest(workflow=workflow):
                names = step_names(workflow_jobs((WORKFLOWS / workflow).read_text())[job])
                self.assertIn(PYYAML_STEP, names)
                self.assertLess(names.index(PYYAML_STEP), names.index(suite))
                self.assertEqual(step_script(PYYAML_STEP, WORKFLOWS / workflow),
                                 step_script(PYYAML_STEP))
        names = step_names(workflow_jobs(WORKFLOW.read_text())["quality-gate"])
        self.assertLess(names.index(MERGE_STEP), names.index(PYYAML_STEP))

    def run_step(self, has_yaml, installs, environment="github-hosted"):
        """(exit code, output, the commands the step ran) for the step's script, with fake
        python3, sudo, and apt-get: python3 imports yaml when the marker file exists, and pip
        or apt-get create it when `installs`."""
        with tempfile.TemporaryDirectory() as tmp:
            bin_dir, marker, log = Path(tmp) / "bin", Path(tmp) / "yaml", Path(tmp) / "log"
            bin_dir.mkdir()
            if has_yaml:
                marker.touch()
            create = f"touch '{marker}'" if installs else ":"
            fakes = {
                "python3": (f'if [ "$1" = -c ]; then [ -e \'{marker}\' ]; exit; fi',
                            f'if [ "$1 $2 $3" = "-m pip install" ]; then {create}; fi'),
                "sudo": ('if [ "$1" = -n ]; then shift; fi', 'exec env "$@"'),
                "apt-get": (f'if [ "$1" = install ]; then {create}; fi',),
            }
            for name, lines in fakes.items():
                logged = f'echo "{name} $*" >> \'{log}\''
                (bin_dir / name).write_text("\n".join(("#!/bin/bash", logged) + lines) + "\n")
                (bin_dir / name).chmod(0o755)
            env = dict(os.environ, PATH=f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
                       RUNNER_ENVIRONMENT=environment)
            result = subprocess.run(["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c",
                                     step_script(PYYAML_STEP)], env=env, capture_output=True,
                                    text=True, check=False)
            ran = log.read_text().splitlines() if log.exists() else []
        return result.returncode, result.stdout + result.stderr, ran

    def test_an_installed_pyyaml_is_kept(self):
        code, output, ran = self.run_step(has_yaml=True, installs=False)
        self.assertEqual(code, 0, output)
        self.assertFalse([line for line in ran if "pip" in line or "apt-get" in line], ran)

    def test_a_hosted_runner_installs_it_with_pip(self):
        code, output, ran = self.run_step(has_yaml=False, installs=True)
        self.assertEqual(code, 0, output)
        self.assertTrue(any(line.startswith("python3 -m pip install") for line in ran), ran)

    def test_a_self_hosted_runner_installs_it_from_the_archive(self):
        code, output, ran = self.run_step(has_yaml=False, installs=True, environment="self-hosted")
        self.assertEqual(code, 0, output)
        self.assertTrue(any(line.startswith("apt-get install") and "python3-yaml" in line
                            for line in ran), ran)

    def test_the_step_fails_naming_pyyaml_when_it_is_still_missing(self):
        for environment in ("github-hosted", "self-hosted"):
            with self.subTest(environment=environment):
                code, output, _ = self.run_step(has_yaml=False, installs=False,
                                                environment=environment)
                self.assertNotEqual(code, 0)
                self.assertIn("PyYAML", output)


if __name__ == "__main__":
    unittest.main()
