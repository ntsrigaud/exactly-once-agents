"""Checks of .github/workflows/eoa-ci.yml: ticket 1.1, AC5 and AC6 (ADR 0009), ticket 2.4,
AC1 and AC5 (the native tier), ticket 2b.3, AC1 and AC2 (sprint-branch pushes; ADR 0011), and
ticket 3.3, AC1 (the smoke matrix); and of .github/workflows/matrix.yml: ticket 3.3, AC2 to
AC4 (`MatrixWorkflow`, below).

The project's own workflow (the template's ci.yml is template-owned and never edited) runs the
native tier on the three runner classes (the static checks, then ruff and mypy, then the unit
and property tests, in the locked environment of a pinned uv), builds eoa-app with buildah on
the two Linux classes,
and runs the all-in-one spike in the GB10 build job. It runs on pull requests and on pushes to
dev, main and the sprint branches, and no job runs Compose (ADR 0011). Every job reads its
runner from a repository variable, with no fallback to a GitHub-hosted runner (ADR 0004).
"""

import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github" / "workflows" / "eoa-ci.yml"
MATRIX_WORKFLOW = ROOT / ".github" / "workflows" / "matrix.yml"

RUNS_ON = re.compile(r"^\$\{\{ fromJSON\(vars(?:\.([A-Z0-9_]+)|\[matrix\.variable\])\) \}\}$")
LINUX_CLASSES = {"BUILD_RUNS_ON", "AMD64_RUNS_ON"}
NATIVE_CLASSES = {"CI_RUNS_ON", "MACOS_RUNS_ON", "AMD64_RUNS_ON"}

# The uv 0.14.0 release archives of the native classes and their sha256, as the release's
# `.sha256` assets publish them (`gh release view 0.14.0 --repo astral-sh/uv --json assets`).
UV_ARCHIVES = {
    "aarch64-unknown-linux-gnu": "8c02faed8eca1fba99194a9ee56c4795ff78d894bb28559cc2898257d7a88fef",
    "x86_64-unknown-linux-gnu": "5ef099434875a9c9178db4c6d058b829f9b0619aaf9258ee38dec848acc216b9",
    "aarch64-apple-darwin": "9f29a3f22aff771cb5695eb5e3f77e359177e6d09ea0278b0aa3928ec6b63fb1",
    "x86_64-apple-darwin": "07fdb9ee2c47f75a690aa112499a47795d16f4d4c6003e1fb039d129a7f75f45",
}


def runner_variables(job):
    """The repository variables a job runs on, one per matrix entry."""
    match = RUNS_ON.match(job["runs-on"])
    if match is None:
        raise AssertionError(f"runs-on is not a bare fromJSON(vars...): {job['runs-on']!r}")
    if match.group(1):
        return {match.group(1)}
    matrix = job["strategy"]["matrix"]
    entries = matrix.get("include") or [{"variable": value} for value in matrix["variable"]]
    return {entry["variable"] for entry in entries}


def scripts(job):
    return "\n".join(step.get("run", "") for step in job["steps"])


def github_glob(pattern):
    """A branch filter pattern as GitHub reads it: `**` crosses `/`, `*` does not."""
    parts = re.split(r"(\*\*|\*)", pattern)
    body = "".join({"**": ".*", "*": "[^/]*"}.get(part, re.escape(part)) for part in parts)
    return re.compile(rf"^{body}$")


class _Null:
    """GitHub's null: any property of it is null, and it reads as false and as ''."""

    def __getattr__(self, name):
        return self

    def __bool__(self):
        return False

    def __str__(self):
        return ""


def _context(value):
    if isinstance(value, dict):
        return type("Context", (), {k: _context(v) for k, v in value.items()})()
    return _Null() if value is None else value


def _evaluate(expression, github, **contexts):
    """Evaluate the expressions the workflows use: property paths of `github` and of the
    other `contexts` given, `==`, `!=`, `!`, `||`, `&&`, string literals, `format()`,
    `always()` and `cancelled()` (a run that is not cancelled). Anything else fails the eval.
    `inputs.class` is read as `inputs.class_`: `class` is no Python name."""
    python = expression.replace("||", " or ").replace("&&", " and ")
    python = re.sub(r"!(?!=)", " not ", python)
    python = re.sub(r"\binputs\.class\b", "inputs.class_", python)
    names = {"github": _context(github), "format": lambda f, *a: f.format(*map(str, a)),
             "always": lambda: True, "cancelled": lambda: False}
    names.update({name: _context(value) for name, value in contexts.items()})
    return eval(python, {"__builtins__": {}}, names)  # noqa: S307 - a pinned repo file


def render(template, github, **contexts):
    """`template` with each `${{ }}` expression replaced by its value."""
    return re.sub(r"\$\{\{(.*?)\}\}",
                  lambda found: str(_evaluate(found.group(1), github, **contexts)), template)


def concurrency(workflow, event, *, ref=None, sha, number=None):
    """The (group, cancel-in-progress) a run of `event` resolves to."""
    if event == "pull_request":
        ref = f"refs/pull/{number}/merge"
    github = {"event_name": event, "ref": ref, "sha": sha,
              "event": {"pull_request": {"number": number} if number else None}}
    block = workflow["concurrency"]
    group = re.sub(r"\$\{\{(.*?)\}\}", lambda m: str(_evaluate(m.group(1), github)),
                   block["group"])
    cancel = block["cancel-in-progress"]
    if isinstance(cancel, str):
        whole = re.fullmatch(r"\$\{\{(.*)\}\}", cancel.strip())
        assert whole, cancel
        cancel = _evaluate(whole.group(1), github)
    return group, bool(cancel)


class EoaWorkflow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = WORKFLOW.read_text(encoding="utf-8")
        cls.workflow = yaml.safe_load(cls.text)
        cls.jobs = cls.workflow["jobs"]

    def jobs_named(self, prefix):
        jobs = {name: job for name, job in self.jobs.items() if name.startswith(prefix)}
        self.assertTrue(jobs, prefix)
        return jobs

    def test_runs_on_pull_requests(self):
        self.assertIn("pull_request", self.workflow[True])

    def test_runs_on_pushes_to_sprint_branches(self):
        # Ticket 2b.3, AC1 (#54): a merge into a sprint branch runs eoa CI on the new tip, so
        # a break between two ticket PRs that pass alone shows at the merge that caused it.
        # The filter names the persistent branches and the sprint branches, never a ticket
        # branch, whose PR run already covers it.
        branches = self.workflow[True]["push"]["branches"]
        for ref in ("dev", "main", "feat/sprint-3-checker", "feat/sprint-2b-debt",
                    "feat/sprint-4/part"):
            with self.subTest(ref=ref):
                self.assertTrue(any(github_glob(pattern).match(ref) for pattern in branches))
        for ref in ("feat/ticket-3.1-matrix", "ci/sprint-branch-ci", "docs/sprint-2-changelog",
                    "feat/sprint", "proto/sprint-1"):
            with self.subTest(ref=ref):
                self.assertFalse(any(github_glob(pattern).match(ref) for pattern in branches))

    def test_concurrency_never_cancels_a_push_run(self):
        # Ticket 2b.3, AC1: a newer head of the same PR cancels the older PR run, since only
        # the latest head matters there. A push run is never cancelled: each merge into a
        # sprint branch keeps its own run, so a break shows at that merge and not only at a
        # later tip, and the push run of a tip never shares a group with a PR run of the same
        # commit (the sprint PR's head is its sprint branch's tip).
        sprint = "refs/heads/feat/sprint-3-checker"
        first = concurrency(self.workflow, "push", ref=sprint, sha="a" * 40)
        second = concurrency(self.workflow, "push", ref=sprint, sha="b" * 40)
        self.assertNotEqual(first[0], second[0])
        self.assertFalse(first[1])
        self.assertFalse(concurrency(self.workflow, "push", ref="refs/heads/dev", sha="c" * 40)[1])
        older = concurrency(self.workflow, "pull_request", number=90, sha="a" * 40)
        newer = concurrency(self.workflow, "pull_request", number=90, sha="b" * 40)
        self.assertEqual(older[0], newer[0])
        self.assertTrue(newer[1])
        self.assertNotEqual(concurrency(self.workflow, "pull_request", number=91, sha="a" * 40)[0],
                            first[0])

    def test_every_job_reads_its_runner_from_a_variable_without_fallback(self):
        for name, job in self.jobs.items():
            with self.subTest(job=name):
                self.assertTrue(runner_variables(job))
        self.assertNotRegex(self.text, r"(ubuntu|macos|windows)-latest|\|\|\s*'")

    def test_native_tier_runs_on_the_three_classes(self):
        variables = set()
        for name, job in self.jobs_named("native").items():
            variables |= runner_variables(job)
            with self.subTest(job=name):
                self.assertIn("make docker-test", scripts(job))
        self.assertEqual(variables, NATIVE_CLASSES)

    def test_image_builds_with_buildah_on_the_two_linux_classes(self):
        jobs = self.jobs_named("image")
        variables = set()
        for name, job in jobs.items():
            variables |= runner_variables(job)
            with self.subTest(job=name):
                self.assertRegex(
                    scripts(job),
                    r"sudo buildah build --isolation chroot --storage-driver vfs\b.*"
                    r"--ignorefile docker/Dockerfile\.dockerignore -f docker/Dockerfile\b")
        self.assertEqual(variables, LINUX_CLASSES)

    def allinone_steps(self, role):
        return [
            step for job in self.jobs_named("image").values() for step in job["steps"]
            if "buildah" in step.get("run", "") and " run " in step.get("run", "")
            and re.search(rf"\ballinone {role}\b", step.get("run", ""))
        ]

    def test_the_spike_runs_allinone_with_buildah_run_on_the_gb10(self):
        spikes = self.allinone_steps("hello")
        self.assertEqual(len(spikes), 1)
        self.assertRegex(spikes[0]["run"], r"sudo buildah run --isolation chroot\b")
        self.assertIn("arm64", spikes[0]["if"])

    def test_the_integration_tier_runs_in_allinone_on_the_gb10(self):
        # The CI form of `make it`: Compose cannot run in a paddock job (ADR 0003), so the
        # entrypoint's `it` role (hello, then pytest /app/tests/integration) runs under the
        # all-in-one launcher inside the built image, hardened as the spike: UID 10001.
        steps = self.allinone_steps("it")
        self.assertEqual(len(steps), 1)
        run = steps[0]["run"]
        self.assertRegex(run, r"sudo buildah run --isolation chroot --storage-driver vfs "
                              r"--user 10001:10001\b")
        self.assertRegex(run, r"/app/docker/entrypoint\.sh allinone it\b")
        self.assertNotRegex(run, r"\|\|\s*true|--cap-add|--privileged|--security-opt")
        self.assertIn("arm64", steps[0]["if"])

    def image_steps(self):
        jobs = self.jobs_named("image")
        self.assertEqual(len(jobs), 1, "one image job, a matrix over the two Linux classes")
        return next(iter(jobs.values()))["steps"]

    def image_step(self, pattern):
        steps = [step for step in self.image_steps() if re.search(pattern, step.get("run", ""))]
        self.assertEqual(len(steps), 1, pattern)
        return steps[0]

    def test_the_smoke_matrix_runs_in_allinone_on_the_gb10_after_the_integration_tier(self):
        # Ticket 3.3, AC1 (#75): the harness's `smoke` matrix (experiments/matrix.yaml, five
        # cells with an expectation each) runs on every PR under the all-in-one launcher,
        # hardened as the integration tier and after it. The harness ends with 1 on a run off
        # its cell's expectation, so the step fails on it as long as nothing swallows the
        # status; the step is bounded under five minutes.
        steps = self.allinone_steps("matrix smoke")
        self.assertEqual(len(steps), 1)
        smoke = steps[0]
        run = smoke["run"]
        self.assertIn("set -euo pipefail", run)
        self.assertRegex(run, r"sudo buildah run --isolation chroot --storage-driver vfs "
                              r"--user 10001:10001\b")
        self.assertRegex(run, r"/app/docker/entrypoint\.sh allinone matrix smoke\s*$")
        self.assertNotRegex(run, r"\|\|\s*(true|:)\b|set \+e|--cap-add|--privileged"
                                 r"|--security-opt")
        self.assertNotIn("continue-on-error", smoke)
        self.assertIn("arm64", smoke["if"])
        self.assertNotIn("always()", smoke["if"])
        self.assertLess(smoke["timeout-minutes"], 5)
        steps = self.image_steps()
        self.assertGreater(steps.index(smoke), steps.index(self.allinone_steps("it")[0]))
        # The harness refuses to run without the commit and the image id (allinone.sh).
        self.assertIn('EOA_GIT_SHA="${GITHUB_SHA}"', run)
        self.assertIn('EOA_IMAGE_ID="${EOA_IMAGE_ID}"', run)
        # A cluster directory and a harness root of its own: the working container keeps
        # what the steps before left.
        clusters = re.findall(r"EOA_ALLINONE_DIR=(\S+)", "\n".join(
            step.get("run", "") for step in steps))
        self.assertEqual(len(clusters), len(set(clusters)), clusters)
        self.assertRegex(run, r"\bEOA_ALLINONE_DIR=/tmp/eoa-allinone-smoke\b")
        self.assertRegex(run, r"\bEOA_HARNESS_ROOT=/tmp/eoa-harness-smoke\b")

    def test_the_image_id_is_read_from_buildah_and_checked_before_the_smoke_matrix(self):
        # The harness records EOA_IMAGE_ID as `sha256:` and 64 hexadecimal digits and refuses
        # another form. The step that reads it from buildah fails by itself on another form,
        # naming what buildah printed, before any run is made.
        step = self.image_step(r"FromImageID")
        run = step["run"]
        self.assertIn("set -euo pipefail", run)
        self.assertIn("sudo buildah inspect --storage-driver vfs --type image "
                      "--format '{{.FromImageID}}' \"${IMAGE}\"", run)
        self.assertIn("^sha256:[0-9a-f]{64}$", run)
        self.assertRegex(run, r"::error::[^\n]*\n\s*exit 1\b")
        self.assertIn('echo "EOA_IMAGE_ID=${image_id}" >> "${GITHUB_ENV}"', run)
        self.assertIn("arm64", step["if"])
        steps = self.image_steps()
        self.assertLess(steps.index(step), steps.index(self.allinone_steps("matrix smoke")[0]))

    def test_the_smoke_runs_and_aggregate_are_uploaded_whatever_the_outcome(self):
        # Ticket 3.3, AC1: the run directories and the aggregate the harness wrote leave the
        # working container as a tar stream (no bind mount) and are uploaded as one artifact,
        # named with the matrix, the commit and the architecture, also when the smoke step
        # failed: a red run is the one whose directories are read.
        steps = self.image_steps()
        smoke = self.allinone_steps("matrix smoke")[0]
        collect = self.image_step(r"\btar -C /tmp/eoa-harness-smoke/experiments/runs -cf - \.")
        self.assertIn("set -euo pipefail", collect["run"])
        self.assertRegex(collect["run"], r"sudo buildah run --isolation chroot --storage-driver "
                                         r"vfs --user 10001:10001\b")
        self.assertRegex(collect["run"], r'\| tar -C "\$\{RUNNER_TEMP\}/smoke" -xf -')
        uploads = [step for step in steps
                   if step.get("uses", "").startswith("actions/upload-artifact@")]
        self.assertEqual(len(uploads), 1)
        upload = uploads[0]
        self.assertEqual(upload["with"]["name"], "smoke-${{ github.sha }}-${{ matrix.arch }}")
        self.assertEqual(upload["with"]["path"], "${{ runner.temp }}/smoke")
        self.assertEqual(upload["with"]["if-no-files-found"], "error")
        for step in (collect, upload):
            with self.subTest(step=step["name"]):
                self.assertIn("always()", step["if"])
                self.assertIn("arm64", step["if"])
                self.assertIn("steps.smoke.conclusion != 'skipped'", step["if"])
                self.assertNotIn("continue-on-error", step)
        self.assertEqual(smoke["id"], "smoke")
        positions = [steps.index(step) for step in (smoke, collect, upload)]
        self.assertEqual(positions, sorted(positions))
        self.assertNotRegex(scripts({"steps": steps}),
                            r"buildah[^\n]*(--volume\b|--mount\b|\s-v\s)")

    def test_no_job_runs_compose(self):
        # Ticket 2b.3, AC2 (#50; ADR 0011): no runner class of ADR 0004 can run Docker
        # Compose, so the Compose launcher stays a local run (`make it`) and no job pretends
        # to run it: the all-in-one step above is CI's form of the integration tier.
        for name, job in self.jobs.items():
            with self.subTest(job=name):
                self.assertNotRegex(scripts(job), r"\b(docker|podman)[ -]compose\b"
                                                  r"|\bmake (it|it-up|it-down)\b")

    def test_third_party_actions_are_pinned_by_commit(self):
        for uses in re.findall(r"uses:\s*(\S+)", self.text):
            with self.subTest(uses=uses):
                self.assertRegex(uses, r"^(\./|[\w.-]+/[\w.-]+@[0-9a-f]{40}$)")

    def test_no_job_uses_setup_python(self):
        # actions/setup-python is for GitHub-hosted runners only (template ADR 0044): on the
        # self-hosted Mac it cannot create /Users/runner.
        uses = [step.get("uses", "") for job in self.jobs.values() for step in job["steps"]]
        self.assertFalse([action for action in uses if action.startswith("actions/setup-python")])

    def native_steps(self):
        jobs = self.jobs_named("native")
        self.assertEqual(len(jobs), 1, "one native job, a matrix over the three classes")
        return next(iter(jobs.values()))["steps"]

    def step_running(self, pattern):
        steps = [step for step in self.native_steps() if re.search(pattern, step.get("run", ""))]
        self.assertEqual(len(steps), 1, pattern)
        return steps[0]

    def test_native_python_312_and_the_locked_dependencies_come_from_pinned_uv(self):
        # The uv 0.14.0 release archive of each class, pinned by the sha256 that the release
        # publishes; uv then installs its managed CPython 3.12 and the locked environment.
        script = self.step_running(r"uv\" sync\b")["run"]
        self.assertIn("set -euo pipefail", script)
        self.assertRegex(script, r"https://github\.com/astral-sh/uv/releases/download/0\.14\.0/")
        for target, sha256 in UV_ARCHIVES.items():
            with self.subTest(target=target):
                self.assertRegex(script, rf"target={re.escape(target)}\s+sha256={sha256}\b")
        self.assertRegex(script, r"sha256sum -c -")
        self.assertRegex(script, r"shasum -a 256 -c -")
        self.assertRegex(script, r"uv\" sync --frozen --python 3\.12 --python-preference "
                                 r"only-managed\b")
        self.assertIn('echo "${UV_PROJECT_ENVIRONMENT}/bin" >> "${GITHUB_PATH}"', script)

    def test_native_tier_runs_check_and_unit_after_the_static_checks(self):
        steps = self.native_steps()
        runs = [step.get("run", "") for step in steps]
        order = [self.step_running(pattern) for pattern in
                 (r"uv\" sync\b", r"^make docker-test$", r"^bash docker/entrypoint\.sh check$",
                  r"^bash docker/entrypoint\.sh unit$")]
        positions = [steps.index(step) for step in order]
        self.assertEqual(positions, sorted(positions), runs)
        for step in order[2:]:
            with self.subTest(step=step["name"]):
                self.assertNotIn("if", step)
                self.assertNotIn("continue-on-error", step)

    def test_native_tier_swallows_no_error(self):
        for step in self.native_steps():
            with self.subTest(step=step.get("name")):
                self.assertNotRegex(step.get("run", ""), r"\|\|\s*(true|:)\b|set \+e")
                self.assertNotIn("continue-on-error", step)

    def test_permissions_are_read_only(self):
        self.assertEqual(self.workflow["permissions"], {"contents": "read"})

    def test_no_script_interpolates_an_expression(self):
        # A value reaches a script through `env:`, never as text pasted into the script.
        for name, job in self.jobs.items():
            with self.subTest(job=name):
                self.assertNotIn("${{", scripts(job))


HEAD = "c" * 40
MERGE = "d" * 40
NO_INPUTS = {"class_": None, "matrix": None, "shards": None}
BUILD_OUTPUTS = {"shards": 8, "shard_list": "[1,2,3,4,5,6,7,8]", "runs": 30, "cells": 18,
                 "total_runs": 540, "prefix": "20261223T040313Z", "image_id": "sha256:" + "a" * 64}


def labeled(label):
    """The contexts of a run that adding `label` to pull request 93 starts."""
    github = {"event_name": "pull_request", "ref": "refs/pull/93/merge", "sha": MERGE,
              "event": {"label": {"name": label},
                        "pull_request": {"number": 93, "head": {"sha": HEAD}}}}
    return github, dict(NO_INPUTS)


def dispatched(runner_class="arm64", matrix="baseline", shards=""):
    """The contexts of a `workflow_dispatch` run on a branch whose tip is `HEAD`."""
    github = {"event_name": "workflow_dispatch", "ref": "refs/heads/feat/sprint-3-baseline",
              "sha": HEAD, "event": {"label": None, "pull_request": None}}
    return github, {"class_": runner_class, "matrix": matrix, "shards": shards}


class MatrixWorkflow(unittest.TestCase):
    """Checks of .github/workflows/matrix.yml: ticket 3.3, AC2 to AC4 (#75).

    The workflow runs a matrix of experiments/matrix.yaml in shards, one job per shard, on
    one image, and builds the matrix's cells.csv over the runs of all shards. The label
    `matrix` on a pull request starts it on that PR's head, on the GB10 class and with the
    `baseline` matrix; `workflow_dispatch` starts it with a class, a matrix and a shard count.
    """

    @classmethod
    def setUpClass(cls):
        cls.text = MATRIX_WORKFLOW.read_text(encoding="utf-8")
        cls.workflow = yaml.safe_load(cls.text)
        cls.jobs = cls.workflow["jobs"]

    def contexts(self, github, inputs, **more):
        """The contexts of a run, with the workflow's own `env` evaluated."""
        env = {name: render(str(value), github, inputs=inputs)
               for name, value in self.workflow["env"].items()}
        return {"inputs": inputs, "env": env, "runner": {"temp": "/tmp/runner"},
                "needs": {"build": {"result": "success", "outputs": BUILD_OUTPUTS},
                          "shard": {"result": "success"}}, **more}

    def render(self, template, event, **more):
        github, inputs = event
        return render(template, github, **self.contexts(github, inputs, **more))

    def step(self, job, pattern):
        steps = [step for step in self.jobs[job]["steps"]
                 if re.search(pattern, step.get("run", "") + step.get("uses", ""))]
        self.assertEqual(len(steps), 1, (job, pattern))
        return steps[0]

    def test_starts_on_a_label_and_on_a_dispatch_with_three_inputs(self):
        triggers = self.workflow[True]
        self.assertEqual(set(triggers), {"pull_request", "workflow_dispatch"})
        self.assertEqual(triggers["pull_request"], {"types": ["labeled"]})
        inputs = triggers["workflow_dispatch"]["inputs"]
        self.assertEqual(set(inputs), {"class", "matrix", "shards"})
        self.assertEqual(inputs["class"]["type"], "choice")
        self.assertEqual(inputs["class"]["options"], ["arm64", "amd64"])
        self.assertEqual(inputs["matrix"]["default"], "baseline")
        # No shard count of its own: an empty input takes the matrix file's.
        self.assertEqual(inputs["shards"]["default"], "")

    def test_only_the_label_matrix_starts_the_jobs(self):
        # Every job hangs on `build`, the one job without `needs`, and `build` runs for the
        # label `matrix` and for a dispatch, and for no other label.
        roots = [name for name, job in self.jobs.items() if "needs" not in job]
        self.assertEqual(roots, ["build"])
        condition = self.jobs["build"]["if"]
        for event, runs in ((labeled("matrix"), True), (labeled("bug"), False),
                            (labeled("matrix-later"), False), (dispatched(), True)):
            with self.subTest(event=event[0]["event"]["label"]):
                self.assertEqual(bool(_evaluate(condition, event[0], inputs=event[1])), runs)
        for name, job in self.jobs.items():
            if name == "build":
                continue
            needs = job["needs"] if isinstance(job["needs"], list) else [job["needs"]]
            with self.subTest(job=name):
                self.assertIn("build", needs)
        # A job that also runs when a shard failed still needs `build` to have succeeded,
        # so another label starts it no more than `build`.
        skipped = self.contexts(*labeled("bug"))
        skipped["needs"] = {"build": {"result": "skipped"}, "shard": {"result": "skipped"}}
        for name, job in self.jobs.items():
            if "cancelled()" in str(job.get("if", "")) or "always()" in str(job.get("if", "")):
                with self.subTest(job=name):
                    self.assertFalse(_evaluate(job["if"].strip("${} "), labeled("bug")[0],
                                               **skipped))

    def test_every_job_reads_its_runner_from_the_class_variables(self):
        # The label run is on the GB10 class, CI_RUNS_ON; a dispatch picks the class, and
        # `amd64` is AMD64_RUNS_ON. No fallback to a GitHub-hosted runner (template ADR 0044).
        runs_on = re.compile(r"^\$\{\{ fromJSON\(vars\[(.+)\]\) \}\}$")
        for name, job in self.jobs.items():
            found = runs_on.match(job["runs-on"])
            self.assertIsNotNone(found, (name, job["runs-on"]))
            for event, variable in ((labeled("matrix"), "CI_RUNS_ON"),
                                    (dispatched("arm64"), "CI_RUNS_ON"),
                                    (dispatched("amd64"), "AMD64_RUNS_ON")):
                with self.subTest(job=name, variable=variable):
                    self.assertEqual(_evaluate(found.group(1), event[0], inputs=event[1]),
                                     variable)
        self.assertNotRegex(self.text, r"(ubuntu|macos|windows)-latest")
        self.assertEqual(set(re.findall(r"\b[A-Z0-9]+_RUNS_ON\b", self.text)),
                         {"CI_RUNS_ON", "AMD64_RUNS_ON"})

    def test_every_job_has_a_bounded_timeout(self):
        for name, job in self.jobs.items():
            with self.subTest(job=name):
                self.assertIsInstance(job["timeout-minutes"], int)
                self.assertTrue(0 < job["timeout-minutes"] <= 60, job["timeout-minutes"])

    def test_a_skipped_job_never_takes_the_check_name_of_a_job_that_ran(self):
        # Every label added to a pull request starts a run, and for any label but `matrix`
        # its jobs are skipped. A PR's checks keep the latest check of each name, so a job
        # skipped under the name of a job of an earlier matrix run would stand in for that
        # job's result: a red cells.csv would read as skipped. GitHub shows a skipped job's
        # name as written, without evaluating it (run 51248052120), so the name of `build`
        # and of `cells` is an expression that gives the plain name only where the job's own
        # condition holds: whether or not the name is evaluated, a skipped job has another.
        matrix_runs = (labeled("matrix"), dispatched(), dispatched("amd64", "smoke", "2"))
        plain = {"build": "build", "cells": "cells.csv"}
        for job, name in plain.items():
            template = self.jobs[job]["name"]
            for event in matrix_runs:
                with self.subTest(job=job, event=event[0]["event_name"]):
                    self.assertEqual(self.render(template, event), name)
        ran = set(plain.values()) | {"shard"} | {f"shard ({n})" for n in range(1, 9)}
        for job in plain:
            template = self.jobs[job]["name"]
            for label in ("bug", "docs", "matrix-later"):
                with self.subTest(job=job, label=label):
                    self.assertNotIn(self.render(template, labeled(label)), ran)
            with self.subTest(job=job, shown="as written"):
                self.assertNotIn(template, ran)
        # The name follows the condition that runs `build`, on which `cells` hangs: every
        # event that runs the jobs gives the plain name, every other one does not.
        condition = self.jobs["build"]["if"]
        for job, name in plain.items():
            for event in (*matrix_runs, labeled("bug"), labeled("matrix-later")):
                runs = bool(_evaluate(condition, event[0], inputs=event[1]))
                with self.subTest(job=job, label=str(event[0]["event"]["label"])):
                    self.assertEqual(self.render(self.jobs[job]["name"], event) == name, runs)
        # A shard's job has no name of its own: GitHub names it `shard (n)` when it runs and
        # `shard` when it is skipped, which is no check of a run either.
        self.assertNotIn("name", self.jobs["shard"])

    def test_a_label_run_takes_the_baseline_matrix_at_the_head_of_the_pull_request(self):
        # AC2: the image is the PR's head, not the merge commit GITHUB_SHA names on a pull
        # request, and the harness records that commit.
        env = self.contexts(*labeled("matrix"))["env"]
        self.assertEqual((env["MATRIX"], env["ARCH"], env["COMMIT"]), ("baseline", "arm64", HEAD))
        self.assertEqual(env["IMAGE"], f"localhost/eoa-app:{HEAD}")
        env = self.contexts(*dispatched("amd64", "smoke", "2"))["env"]
        self.assertEqual((env["MATRIX"], env["ARCH"], env["COMMIT"]), ("smoke", "amd64", HEAD))
        self.assertEqual(env["SHARDS_INPUT"], "2")
        checkout = self.step("build", r"^actions/checkout@")
        self.assertEqual(checkout["with"]["ref"], "${{ env.COMMIT }}")
        self.assertIs(checkout["with"]["persist-credentials"], False)
        self.assertRegex(
            scripts(self.jobs["build"]),
            r"sudo buildah build --isolation chroot --storage-driver vfs\b.*"
            r"--ignorefile docker/Dockerfile\.dockerignore -f docker/Dockerfile -t \"\$\{IMAGE\}\"")

    def test_the_inputs_are_checked_before_they_are_used(self):
        # A dispatch's inputs are data: the first script checks their form, and that the
        # class asked for is the architecture of the runner the job landed on.
        steps = self.jobs["build"]["steps"]
        check = self.step("build", r"\$\{RUNNER_ARCH\}")
        self.assertLess(steps.index(check), steps.index(self.step("build", r"buildah build\b")))
        for pattern in (r'"\$\{MATRIX\}" =~ \^\[a-z\]\[a-z0-9-\]\{0,31\}\$',
                        r'"\$\{SHARDS_INPUT\}" =~ \^\[1-9\]\[0-9\]\{0,2\}\$',
                        r'"\$\{COMMIT\}" =~ \^\[0-9a-f\]\{40\}\$',
                        r"arm64-ARM64\|amd64-X64\)"):
            with self.subTest(pattern=pattern):
                self.assertRegex(check["run"], pattern)

    def test_the_shard_count_is_the_one_the_matrix_file_gives(self):
        # AC2: `python -m eoa.harness show` in the built image gives the shard count, the
        # runs per cell and the cells; no count is written in the workflow. One job per shard.
        plan = self.step("build", r"python -m eoa\.harness show\b")
        self.assertRegex(plan["run"], r'-- python -m eoa\.harness show "\$\{MATRIX\}"')
        outputs = self.jobs["build"]["outputs"]
        for name in ("shards", "shard_list", "runs", "cells", "total_runs", "prefix", "image_id"):
            with self.subTest(output=name):
                self.assertRegex(outputs[name], rf"^\$\{{\{{ steps\.\w+\.outputs\.{name} \}}\}}$")
                self.assertRegex(scripts(self.jobs["build"]),
                                 rf'echo "{name}=\$\{{\w+\}}" >> "\$\{{GITHUB_OUTPUT\}}"')
        shard = self.jobs["shard"]
        self.assertEqual(shard["strategy"]["matrix"]["shard"],
                         "${{ fromJSON(needs.build.outputs.shard_list) }}")
        self.assertIs(shard["strategy"]["fail-fast"], False)
        self.assertEqual(shard["env"]["SHARD"], "${{ matrix.shard }}")
        self.assertEqual(shard["env"]["SHARDS"], "${{ needs.build.outputs.shards }}")
        self.assertNotRegex(self.text, r"--shard \S*\d|shard: \[")

    def test_each_shard_runs_the_matrix_in_allinone_on_the_one_image(self):
        # One image for every shard: `build` pushes it to an artifact, and each later job
        # loads it and stops unless its id is the one `build` read. The harness gets the
        # commit, that image id and the execution's one prefix.
        push = self.step("build", r"buildah push\b")
        self.assertRegex(push["run"], r'sudo buildah push --storage-driver vfs "\$\{IMAGE\}" '
                                      r'"oci-archive:\$\{RUNNER_TEMP\}/eoa-app\.tar"')
        image = "eoa-app-${{ env.COMMIT }}-${{ env.ARCH }}"
        self.assertEqual(self.step("build", r"^actions/upload-artifact@")["with"]["name"], image)
        for name in ("shard", "cells"):
            with self.subTest(job=name):
                job = self.jobs[name]
                downloads = [step for step in job["steps"]
                             if step.get("uses", "").startswith("actions/download-artifact@")
                             and step["with"].get("name") == image]
                self.assertEqual(len(downloads), 1)
                load = self.step(name, r"buildah pull\b")
                self.assertRegex(load["run"], r'sudo buildah pull --storage-driver vfs '
                                              r'"oci-archive:\$\{RUNNER_TEMP\}/image/eoa-app\.tar"')
                self.assertRegex(load["run"], r'"\$\{loaded\}" != "\$\{EOA_IMAGE_ID\}"[^\n]*\n'
                                              r"\s*echo \"::error::[^\n]*\n\s*exit 1\b")
                self.assertEqual(job["env"]["EOA_IMAGE_ID"],
                                 "${{ needs.build.outputs.image_id }}")
                self.assertEqual(job["env"]["EOA_RUN_PREFIX"],
                                 "${{ needs.build.outputs.prefix }}")
        run = self.step("shard", r"\ballinone matrix\b")
        self.assertEqual(run["id"], "run")
        self.assertRegex(run["run"], r"sudo buildah run --isolation chroot --storage-driver vfs "
                                     r"--user 10001:10001\b")
        self.assertRegex(run["run"], r'/app/docker/entrypoint\.sh allinone matrix "\$\{MATRIX\}" '
                                     r'--shard "\$\{SHARD\}/\$\{SHARDS\}"\s*$')
        for variable in ('EOA_GIT_SHA="${COMMIT}"', 'EOA_IMAGE_ID="${EOA_IMAGE_ID}"',
                         'EOA_RUN_PREFIX="${EOA_RUN_PREFIX}"', "EOA_HARNESS_ROOT=/tmp/eoa-harness"):
            with self.subTest(variable=variable):
                self.assertIn(variable, run["run"])
        self.assertNotIn("if", run)

    def test_a_shard_uploads_its_runs_named_with_matrix_commit_architecture_and_shard(self):
        # AC2: the artifact of shard 3 of 8 of the label run, and of a dispatched one. Its
        # run directories lie in one directory named for the shard, so the artifacts of all
        # shards unpack side by side and no shard's directory lands on another's.
        steps = self.jobs["shard"]["steps"]
        collect = self.step("shard", r"\btar -C /tmp/eoa-harness/experiments/runs -cf - \.")
        self.assertRegex(collect["run"], r'\| tar -C "\$\{RUNNER_TEMP\}/upload/'
                                         r'shard-\$\{SHARD\}of\$\{SHARDS\}" -xf -')
        upload = self.step("shard", r"^actions/upload-artifact@")
        self.assertEqual(upload["with"]["path"], "${{ runner.temp }}/upload")
        self.assertEqual(upload["with"]["if-no-files-found"], "error")
        self.assertEqual(
            self.render(upload["with"]["name"], labeled("matrix"), matrix={"shard": 3}),
            f"baseline-{HEAD}-arm64-shard-3of8")
        self.assertEqual(
            self.render(upload["with"]["name"], dispatched("amd64", "smoke"), matrix={"shard": 1}),
            f"smoke-{HEAD}-amd64-shard-1of8")
        for step in (collect, upload):
            with self.subTest(step=step["name"]):
                self.assertIn("always()", step["if"])
                self.assertIn("steps.run.conclusion != 'skipped'", step["if"])
        run = self.step("shard", r"\ballinone matrix\b")
        positions = [steps.index(step) for step in (run, collect, upload)]
        self.assertEqual(positions, sorted(positions))

    def test_the_final_job_builds_cells_csv_over_the_runs_of_all_shards(self):
        # AC2: a shard holds some runs of every cell, so the matrix's cells.csv is the
        # checker's aggregate over the run directories of all shards, never the shards' files
        # joined. Before it is published, the run directories must be exactly the runs the
        # matrix defines, and each row must hold the matrix's runs per cell.
        cells = self.jobs["cells"]
        self.assertEqual(cells["needs"], ["build", "shard"])
        for shard, runs in (("success", True), ("failure", True)):
            contexts = self.contexts(*labeled("matrix"))
            contexts["needs"]["shard"]["result"] = shard
            with self.subTest(shard=shard):
                self.assertEqual(bool(_evaluate(cells["if"].strip("${} "), labeled("matrix")[0],
                                                **contexts)), runs)
        download = [step for step in cells["steps"] if "pattern" in step.get("with", {})]
        self.assertEqual(len(download), 1)
        self.assertEqual(self.render(download[0]["with"]["pattern"], labeled("matrix")),
                         f"baseline-{HEAD}-arm64-shard-*")
        # Each artifact holds one directory named for its shard, so unpacked into one
        # directory the shards stay apart, whether one artifact matches or several (the
        # action unpacks a lone match without a directory of its own unless merged).
        self.assertIs(download[0]["with"]["merge-multiple"], True)
        self.assertEqual(download[0]["with"]["path"], "${{ runner.temp }}/shards")
        script = scripts(cells)
        self.assertRegex(script, r'-- python -m eoa\.harness list "\$\{MATRIX\}" '
                                 r'--prefix "\$\{EOA_RUN_PREFIX\}"')
        self.assertRegex(script, r"\bdiff \S+expected\S+ \S+made\S+")
        self.assertRegex(script, r"-- python -m eoa\.checker aggregate /tmp/eoa-cells/runs "
                                 r"/tmp/cells\.csv")
        self.assertRegex(script, r'-v cells="\$\{CELLS\}" -v runs="\$\{RUNS\}"')
        self.assertNotRegex(script, r"cells-\S*\.csv")
        for name in ("CELLS", "RUNS", "TOTAL_RUNS"):
            with self.subTest(variable=name):
                self.assertEqual(cells["env"][name],
                                 f"${{{{ needs.build.outputs.{name.lower()} }}}}")
        steps = cells["steps"]
        order = [download[0]] + [self.step("cells", pattern) for pattern in
                 (r"uploaded by", r"eoa\.harness list\b", r"eoa\.checker aggregate\b",
                  r'-v cells="', r"^actions/upload-artifact@")]
        positions = [steps.index(step) for step in order]
        self.assertEqual(positions, sorted(positions))

    def gather(self, shards):
        """Run the `cells` step that puts the shards' run directories side by side, on
        `shards` ({shard directory: [run directory, ...]}) as the download leaves them.
        Gives the step's result and what it left under runs/: {run directory: its shard}."""
        script = self.step("cells", r"uploaded by")["run"]
        with tempfile.TemporaryDirectory() as temp:
            for shard, runs in shards.items():
                directory = Path(temp, "shards", shard)
                directory.mkdir(parents=True)
                (directory / f"cells-{shard}.csv").write_text("", encoding="utf-8")
                for run in runs:
                    (directory / run).mkdir()
                    (directory / run / "verdict.json").write_text(shard, encoding="utf-8")
            result = subprocess.run(
                ["bash", "-c", script], capture_output=True, text=True, check=False,
                env={"PATH": os.environ["PATH"], "RUNNER_TEMP": temp})
            made = {path.name: (path / "verdict.json").read_text(encoding="utf-8")
                    for path in Path(temp, "runs").glob("*") if path.is_dir()}
        return result, made

    def test_the_runs_of_all_shards_are_put_side_by_side(self):
        result, made = self.gather({"shard-1of2": ["p-cell-a-0", "p-cell-b-1"],
                                    "shard-2of2": ["p-cell-a-1", "p-cell-b-0"]})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(made, {"p-cell-a-0": "shard-1of2", "p-cell-b-1": "shard-1of2",
                                "p-cell-a-1": "shard-2of2", "p-cell-b-0": "shard-2of2"})
        # A lone shard, and no shard at all: the step gathers what there is, and the check
        # against the matrix's own list of runs, the next step, judges it.
        result, made = self.gather({"shard-1of1": ["p-cell-a-0"]})
        self.assertEqual((result.returncode, made), (0, {"p-cell-a-0": "shard-1of1"}),
                         result.stdout + result.stderr)
        result, made = self.gather({})
        self.assertEqual((result.returncode, made), (0, {}), result.stdout + result.stderr)

    def test_a_run_directory_uploaded_by_two_shards_fails_the_cells_job(self):
        # Two shards that both made one run are a partition gone wrong: merged into one
        # directory, one copy would silently replace the other and the count of run
        # directories would still be the matrix's. The step fails, names the run directory
        # and both shards, and gathers nothing for the aggregate.
        result, made = self.gather({"shard-1of3": ["p-cell-a-0", "p-cell-b-1"],
                                    "shard-2of3": ["p-cell-a-1"],
                                    "shard-3of3": ["p-cell-b-1", "p-cell-b-0"]})
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        errors = [line for line in result.stdout.splitlines() if line.startswith("::error::")]
        self.assertEqual(len(errors), 1, result.stdout + result.stderr)
        for part in ("p-cell-b-1", "shard-1of3", "shard-3of3"):
            with self.subTest(part=part):
                self.assertIn(part, errors[0])
        self.assertNotIn("shard-2of3", errors[0])
        self.assertEqual(made, {})

    def test_cells_csv_is_uploaded_named_with_matrix_commit_and_architecture(self):
        upload = self.step("cells", r"^actions/upload-artifact@")
        self.assertEqual(self.render(upload["with"]["name"], labeled("matrix")),
                         f"baseline-{HEAD}-arm64-cells")
        self.assertEqual(self.render(upload["with"]["name"], dispatched("amd64", "smoke")),
                         f"smoke-{HEAD}-amd64-cells")
        self.assertEqual(upload["with"]["path"], "${{ runner.temp }}/cells/cells.csv")
        self.assertEqual(upload["with"]["if-no-files-found"], "error")
        # Published only when every step before passed.
        self.assertNotIn("if", upload)

    def test_no_script_interpolates_an_expression(self):
        # An input, a label and a branch name are data: they reach a script through `env:`.
        for name, job in self.jobs.items():
            with self.subTest(job=name):
                self.assertNotIn("${{", scripts(job))

    def test_no_step_swallows_an_error_binds_a_mount_or_runs_compose(self):
        self.assertNotRegex(self.text, r"continue-on-error")
        for name, job in self.jobs.items():
            script = scripts(job)
            with self.subTest(job=name):
                self.assertNotRegex(script, r"\|\|\s*(true|:)\b|set \+e")
                self.assertNotRegex(script, r"buildah[^\n]*(--volume\b|--mount\b|\s-v\s)"
                                            r"|--cap-add|--privileged|--security-opt")
                self.assertNotRegex(script, r"\b(docker|podman)[ -]compose\b|\bmake \w")
            for step in job["steps"]:
                if "run" in step:
                    with self.subTest(job=name, step=step["name"]):
                        self.assertIn("set -euo pipefail", step["run"])

    def test_third_party_actions_are_pinned_by_commit(self):
        uses = [step["uses"] for job in self.jobs.values() for step in job["steps"]
                if "uses" in step]
        self.assertEqual(len(uses), len(re.findall(r"^\s+uses: ", self.text, re.MULTILINE)))
        for action in uses:
            with self.subTest(uses=action):
                self.assertRegex(action, r"^[\w.-]+/[\w.-]+@[0-9a-f]{40}$")

    def test_permissions_are_read_only(self):
        self.assertEqual(self.workflow["permissions"], {"contents": "read"})
        for name, job in self.jobs.items():
            with self.subTest(job=name):
                self.assertNotIn("permissions", job)

    def test_runs_of_one_pull_request_or_branch_queue(self):
        # A second label run of the same pull request waits for the first: it is not
        # cancelled, and a label other than `matrix` never takes the group of a matrix run,
        # so the run it starts and skips neither cancels a matrix run nor takes the place of
        # a waiting one. A dispatch's group holds its matrix and its class: an `arm64` and an
        # `amd64` dispatch of one matrix on one branch run on different runners and neither
        # waits for the other, nor does a third replace the one that waits.
        block = self.workflow["concurrency"]
        self.assertIs(block["cancel-in-progress"], False)
        groups = [render(block["group"], github, inputs=inputs) for github, inputs in
                  (labeled("matrix"), labeled("bug"), labeled("docs"), dispatched(),
                   dispatched("amd64"), dispatched("arm64", "smoke"),
                   dispatched("amd64", "smoke"))]
        self.assertEqual(len(set(groups)), len(groups), groups)
        self.assertEqual(groups[0], render(block["group"], *labeled("matrix")[:1],
                                           inputs=labeled("matrix")[1]))
        # The shard count is no part of the group: two dispatches of one matrix on one class
        # share the runners, and queue.
        self.assertEqual(render(block["group"], dispatched("amd64", "smoke", "2")[0],
                                inputs=dispatched("amd64", "smoke", "2")[1]), groups[-1])


if __name__ == "__main__":
    unittest.main()
