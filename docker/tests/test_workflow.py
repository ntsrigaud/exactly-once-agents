"""Checks of .github/workflows/eoa-ci.yml: ticket 1.1, AC5 and AC6 (ADR 0009), ticket 2.4,
AC1 and AC5 (the native tier), ticket 2b.3, AC1 and AC2 (sprint-branch pushes; ADR 0011), and
ticket 3.3, AC1 (the smoke matrix); and of .github/workflows/matrix.yml: ticket 3.3, AC2 to
AC4 (`MatrixWorkflow`, below); and of the step that copies a shard's runs out of the working
container in both workflows: ticket 3b.1 (#102), AC1 to AC3 (`CopyOutOfTheContainer`, below),
with the other values that leave a working container on standard output (cells.csv, the run
list, the numbers of the matrix), and the reads of a short copy again (#154).

The project's own workflow (the template's ci.yml is template-owned and never edited) runs the
native tier on the three runner classes (the static checks, then ruff and mypy, then the unit
and property tests, in the locked environment of a pinned uv), builds eoa-app with buildah on
the two Linux classes,
and runs the all-in-one spike in the GB10 build job. It runs on pull requests and on pushes to
dev, main and the sprint branches, and no job runs Compose (ADR 0011). Every job reads its
runner from a repository variable, with no fallback to a GitHub-hosted runner (ADR 0004).
"""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from typing import ClassVar

import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github" / "workflows" / "eoa-ci.yml"
MATRIX_WORKFLOW = ROOT / ".github" / "workflows" / "matrix.yml"
BENCH_WORKFLOW = ROOT / ".github" / "workflows" / "bench.yml"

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
    names = {
        "github": _context(github),
        "format": lambda f, *a: f.format(*map(str, a)),
        "always": lambda: True,
        "cancelled": lambda: False,
    }
    names.update({name: _context(value) for name, value in contexts.items()})
    return eval(python, {"__builtins__": {}}, names)


def render(template, github, **contexts):
    """`template` with each `${{ }}` expression replaced by its value."""
    return re.sub(
        r"\$\{\{(.*?)\}\}",
        lambda found: str(_evaluate(found.group(1), github, **contexts)),
        template,
    )


def concurrency(workflow, event, *, ref=None, sha, number=None):
    """The (group, cancel-in-progress) a run of `event` resolves to."""
    if event == "pull_request":
        ref = f"refs/pull/{number}/merge"
    github = {
        "event_name": event,
        "ref": ref,
        "sha": sha,
        "event": {"pull_request": {"number": number} if number else None},
    }
    block = workflow["concurrency"]
    group = re.sub(r"\$\{\{(.*?)\}\}", lambda m: str(_evaluate(m.group(1), github)), block["group"])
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
        for ref in (
            "dev",
            "main",
            "feat/sprint-3-checker",
            "feat/sprint-2b-debt",
            "feat/sprint-4/part",
        ):
            with self.subTest(ref=ref):
                self.assertTrue(any(github_glob(pattern).match(ref) for pattern in branches))
        for ref in (
            "feat/ticket-3.1-matrix",
            "ci/sprint-branch-ci",
            "docs/sprint-2-changelog",
            "feat/sprint",
            "proto/sprint-1",
        ):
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
        self.assertNotEqual(
            concurrency(self.workflow, "pull_request", number=91, sha="a" * 40)[0], first[0]
        )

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
                    r"--ignorefile docker/Dockerfile\.dockerignore -f docker/Dockerfile\b",
                )
        self.assertEqual(variables, LINUX_CLASSES)

    def allinone_steps(self, role):
        return [
            step
            for job in self.jobs_named("image").values()
            for step in job["steps"]
            if "buildah" in step.get("run", "")
            and " run " in step.get("run", "")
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
        self.assertRegex(
            run,
            r"sudo buildah run --isolation chroot --storage-driver vfs "
            r"--user 10001:10001\b",
        )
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
        # Ticket 3.3, AC1 (#75): the harness's `smoke` matrix (experiments/matrix.yaml, eight
        # cells with an expectation each since ticket 4c.2, #17: five without a fix and one
        # for each fix value) runs on every PR under the all-in-one launcher,
        # hardened as the integration tier and after it. The harness ends with 1 on a run off
        # its cell's expectation, so the step fails on it as long as nothing swallows the
        # status; the step is bounded under five minutes. Its 15 runs without a fix took 26 s
        # of the step on the GB10 (eoa CI run 51810631714).
        steps = self.allinone_steps("matrix smoke")
        self.assertEqual(len(steps), 1)
        smoke = steps[0]
        run = smoke["run"]
        self.assertIn("set -euo pipefail", run)
        self.assertRegex(
            run,
            r"sudo buildah run --isolation chroot --storage-driver vfs "
            r"--user 10001:10001\b",
        )
        self.assertRegex(run, r"/app/docker/entrypoint\.sh allinone matrix smoke\s*$")
        self.assertNotRegex(
            run,
            r"\|\|\s*(true|:)\b|set \+e|--cap-add|--privileged"
            r"|--security-opt",
        )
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
        clusters = re.findall(
            r"EOA_ALLINONE_DIR=(\S+)", "\n".join(step.get("run", "") for step in steps)
        )
        self.assertEqual(len(clusters), len(set(clusters)), clusters)
        self.assertRegex(run, r"\bEOA_ALLINONE_DIR=/tmp/eoa-allinone-smoke\b")
        self.assertRegex(run, r"\bEOA_HARNESS_ROOT=/tmp/eoa-harness-smoke\b")

    def test_the_runs_of_the_smoke_matrix_fit_in_half_the_bound_of_their_step(self):
        # Ticket 4c.2 (#17), AC2: the smoke matrix gained three cells with a fix, 24 runs in
        # all, and whoever adds a cell meets this bound before the step's timeout does. On
        # the GB10 the slowest run of the step took 1.77 s and the stack was up 5 s after the
        # step began (eoa CI run 51810631714); a run with a fix took 1.67 s in the integration
        # tier of the same job. At 4 s a run and 10 s for the stack, the matrix must fit in
        # half the step's bound.
        smoke = yaml.safe_load((ROOT / "experiments" / "matrix.yaml").read_text(encoding="utf-8"))
        smoke = smoke["matrices"]["smoke"]
        runs = smoke["runs"] * len(smoke["cells"])
        self.assertEqual(runs, 24)
        bound_s = self.allinone_steps("matrix smoke")[0]["timeout-minutes"] * 60
        self.assertLessEqual(runs * 4 + 10, bound_s / 2)

    def test_the_image_id_is_read_from_buildah_and_checked_before_the_smoke_matrix(self):
        # The harness records EOA_IMAGE_ID as `sha256:` and 64 hexadecimal digits and refuses
        # another form. The step that reads it from buildah fails by itself on another form,
        # naming what buildah printed, before any run is made.
        step = self.image_step(r"FromImageID")
        run = step["run"]
        self.assertIn("set -euo pipefail", run)
        self.assertIn(
            "sudo buildah inspect --storage-driver vfs --type image "
            "--format '{{.FromImageID}}' \"${IMAGE}\"",
            run,
        )
        self.assertIn("^sha256:[0-9a-f]{64}$", run)
        self.assertRegex(run, r"::error::[^\n]*\n\s*exit 1\b")
        self.assertIn('echo "EOA_IMAGE_ID=${image_id}" >> "${GITHUB_ENV}"', run)
        self.assertIn("arm64", step["if"])
        steps = self.image_steps()
        self.assertLess(steps.index(step), steps.index(self.allinone_steps("matrix smoke")[0]))

    def test_the_smoke_runs_and_aggregate_are_uploaded_whatever_the_outcome(self):
        # Ticket 3.3, AC1: the run directories and the aggregate the harness wrote leave the
        # working container (no bind mount) and are uploaded as one artifact, named with the
        # matrix, the commit and the architecture, also when the smoke step failed: a red run
        # is the one whose directories are read. Ticket 3b.1 (#102): they leave it as an
        # archive whose digest is checked, never as a tar stream extracted from a live pipe
        # (`CopyOutOfTheContainer`, below, runs the step).
        steps = self.image_steps()
        smoke = self.allinone_steps("matrix smoke")[0]
        collect = self.image_step(r"\bsha256sum\b")
        self.assertIn("set -euo pipefail", collect["run"])
        self.assertRegex(
            collect["run"],
            r"sudo buildah run --isolation chroot --storage-driver "
            r"vfs --user 10001:10001\b",
        )
        self.assertNotRegex(collect["run"], r"-cf -|\|\s*tar\b")
        self.assertEqual(collect["env"]["RUNS_DIR"], "/tmp/eoa-harness-smoke/experiments/runs")
        self.assertEqual(collect["env"]["DEST"], "${{ runner.temp }}/smoke")
        uploads = [
            step for step in steps if step.get("uses", "").startswith("actions/upload-artifact@")
        ]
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
        self.assertNotRegex(
            scripts({"steps": steps}), r"buildah[^\n]*(--volume\b|--mount\b|\s-v\s)"
        )

    def test_no_job_runs_compose(self):
        # Ticket 2b.3, AC2 (#50; ADR 0011): no runner class of ADR 0004 can run Docker
        # Compose, so the Compose launcher stays a local run (`make it`) and no job pretends
        # to run it: the all-in-one step above is CI's form of the integration tier.
        for name, job in self.jobs.items():
            with self.subTest(job=name):
                self.assertNotRegex(
                    scripts(job),
                    r"\b(docker|podman)[ -]compose\b"
                    r"|\bmake (it|it-up|it-down)\b",
                )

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
        self.assertRegex(
            script,
            r"uv\" sync --frozen --python 3\.12 --python-preference "
            r"only-managed\b",
        )
        self.assertIn('echo "${UV_PROJECT_ENVIRONMENT}/bin" >> "${GITHUB_PATH}"', script)

    def test_native_tier_runs_check_and_unit_after_the_static_checks(self):
        steps = self.native_steps()
        runs = [step.get("run", "") for step in steps]
        order = [
            self.step_running(pattern)
            for pattern in (
                r"uv\" sync\b",
                r"^make docker-test$",
                r"^bash docker/entrypoint\.sh check$",
                r"^bash docker/entrypoint\.sh unit$",
            )
        ]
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
# The prefix of an execution, which its run ids start with.
PREFIX = "20261223T075329Z"
NO_INPUTS = {"class_": None, "matrix": None, "shards": None}
BUILD_OUTPUTS = {
    "shards": 8,
    "shard_list": "[1,2,3,4,5,6,7,8]",
    "runs": 30,
    "cells": 18,
    "total_runs": 540,
    "prefix": "20261223T040313Z",
    "image_id": "sha256:" + "a" * 64,
}


def labeled(label):
    """The contexts of a run that adding `label` to pull request 93 starts."""
    github = {
        "event_name": "pull_request",
        "ref": "refs/pull/93/merge",
        "sha": MERGE,
        "event": {"label": {"name": label}, "pull_request": {"number": 93, "head": {"sha": HEAD}}},
    }
    return github, dict(NO_INPUTS)


def dispatched(runner_class="arm64", matrix="baseline", shards=""):
    """The contexts of a `workflow_dispatch` run on a branch whose tip is `HEAD`."""
    github = {
        "event_name": "workflow_dispatch",
        "ref": "refs/heads/feat/sprint-3-baseline",
        "sha": HEAD,
        "event": {"label": None, "pull_request": None},
    }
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
        env = {
            name: render(str(value), github, inputs=inputs)
            for name, value in self.workflow["env"].items()
        }
        return {
            "inputs": inputs,
            "env": env,
            "runner": {"temp": "/tmp/runner"},
            "needs": {
                "build": {"result": "success", "outputs": BUILD_OUTPUTS},
                "shard": {"result": "success"},
            },
            **more,
        }

    def render(self, template, event, **more):
        github, inputs = event
        return render(template, github, **self.contexts(github, inputs, **more))

    def step(self, job, pattern):
        steps = [
            step
            for step in self.jobs[job]["steps"]
            if re.search(pattern, step.get("run", "") + step.get("uses", ""))
        ]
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
        for event, runs in (
            (labeled("matrix"), True),
            (labeled("bug"), False),
            (labeled("matrix-later"), False),
            (dispatched(), True),
        ):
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
                    self.assertFalse(
                        _evaluate(job["if"].strip("${} "), labeled("bug")[0], **skipped)
                    )

    def test_every_job_reads_its_runner_from_the_class_variables(self):
        # The label run is on the GB10 class, CI_RUNS_ON; a dispatch picks the class, and
        # `amd64` is AMD64_RUNS_ON. No fallback to a GitHub-hosted runner (template ADR 0044).
        runs_on = re.compile(r"^\$\{\{ fromJSON\(vars\[(.+)\]\) \}\}$")
        for name, job in self.jobs.items():
            found = runs_on.match(job["runs-on"])
            self.assertIsNotNone(found, (name, job["runs-on"]))
            for event, variable in (
                (labeled("matrix"), "CI_RUNS_ON"),
                (dispatched("arm64"), "CI_RUNS_ON"),
                (dispatched("amd64"), "AMD64_RUNS_ON"),
            ):
                with self.subTest(job=name, variable=variable):
                    self.assertEqual(_evaluate(found.group(1), event[0], inputs=event[1]), variable)
        self.assertNotRegex(self.text, r"(ubuntu|macos|windows)-latest")
        self.assertEqual(
            set(re.findall(r"\b[A-Z0-9]+_RUNS_ON\b", self.text)), {"CI_RUNS_ON", "AMD64_RUNS_ON"}
        )

    # What a job has taken on the amd64 class, the slower of the two, in minutes (ticket 4c.4,
    # #163; the times are those of PR #162 and of its review, which read them in the run API):
    #   BEFORE_THE_RUNS   a shard job before its first run, the slowest seen of each step: set
    #                     up and buildah 2.1, the image download 25.6 (run 51354658844), the
    #                     image load 2.7. The slowest whole job seen took 26 min 57 s to get
    #                     there (the same run), and run 51751922004 took 20 min 24 s.
    #   SLOW_RUN_S        a run, in seconds, as the mean over a shard: the slow bound of PR
    #                     #162, where 3.44 s was measured without a fix. The client's timeout
    #                     is 10 s (src/eoa/services/client.py), the lock wait 3 s
    #                     (src/eoa/services/dedup.py).
    #   AFTER_THE_RUNS    a shard job's copy out of the container and its upload.
    #   AFTER_THE_IMAGE   the `cells` job once the image is loaded, for the run directories of
    #                     the largest matrix: 30 s were measured for 15 runs, nearly all of it
    #                     the start of `buildah run`; 2,160 run directories were not measured.
    # MARGIN is what a bound adds to the slowest job: a quarter, so the slowest job ends with a
    # fifth of its bound left. A bound is that, rounded up to a quarter of an hour.
    BEFORE_THE_RUNS = 2.1 + 25.6 + 2.7
    SLOW_RUN_S = 10
    AFTER_THE_RUNS = 1
    AFTER_THE_IMAGE = 2
    MARGIN = 1.25
    # GitHub's own limit on a job, in minutes: a bound above it bounds nothing.
    JOB_LIMIT = 360

    def matrices(self):
        """The matrices of the committed experiments/matrix.yaml, which the image carries."""
        file = ROOT / "experiments" / "matrix.yaml"
        return yaml.safe_load(file.read_text(encoding="utf-8"))["matrices"]

    def slowest_shard_job(self, matrix):
        """The minutes a shard job of `matrix` takes with every step at its slowest."""
        runs = -(-matrix["runs"] * len(matrix["cells"]) // matrix["shards"])
        return self.BEFORE_THE_RUNS + runs * self.SLOW_RUN_S / 60 + self.AFTER_THE_RUNS

    def slowest_cells_job(self):
        return self.BEFORE_THE_RUNS + self.AFTER_THE_IMAGE

    def slowest_first_pass(self):
        """The minutes from the image to the end of the `full` matrix on the amd64 class
        with one runner of its pair out: every shard job at its slowest, one at a time, then
        the `cells` job. The retention is counted from the image, so `build` is not in it."""
        full = self.matrices()["full"]
        return full["shards"] * self.slowest_shard_job(full) + self.slowest_cells_job()

    def bound(self, slowest):
        """The bound of a job whose slowest time is `slowest` minutes: MARGIN over it, rounded
        up to a quarter of an hour."""
        return -(-slowest * self.MARGIN // 15) * 15

    def test_every_job_has_a_bounded_timeout(self):
        # Ticket 4c.4 (#163), AC1. No number stands for "bounded" here: a job's bound is an
        # integer under GitHub's own limit, and the two tests below hold the bound of each
        # job that runs a matrix against what that job does. `build` builds the image once,
        # whatever the matrix: its bound is unchanged, and bench.yml's job counts on it.
        for name, job in self.jobs.items():
            with self.subTest(job=name):
                self.assertIsInstance(job["timeout-minutes"], int)
                self.assertTrue(0 < job["timeout-minutes"] <= self.JOB_LIMIT)
        self.assertEqual(
            {name: job["timeout-minutes"] for name, job in self.jobs.items()},
            {"build": 30, "shard": 90, "cells": 45},
        )

    def test_the_slowest_shard_job_of_every_matrix_leaves_a_fifth_of_the_bound(self):
        # Ticket 4c.4 (#163), AC1 and AC2. The shard job's steps share its bound, and what
        # grows with the matrix file is the runs of a shard: whoever changes a matrix's
        # shard count meets this rule before a job meets its bound. `full` has the largest
        # shards, 216 runs: 30.4 minutes before the runs, 36 for them at 10 s a run and 1
        # after, 67.4, which is 84.3 with the margin, hence 90. At the times measured (20.4
        # minutes before, 3.44 s a run) such a job ends at about 34 minutes.
        bound = self.jobs["shard"]["timeout-minutes"]
        matrices = self.matrices()
        for name, matrix in matrices.items():
            with self.subTest(matrix=name):
                self.assertLessEqual(self.slowest_shard_job(matrix) * self.MARGIN, bound)
        slowest = max(self.slowest_shard_job(matrix) for matrix in matrices.values())
        self.assertEqual(slowest, self.slowest_shard_job(matrices["full"]))
        self.assertAlmostEqual(slowest, 67.4)
        self.assertEqual(bound, self.bound(slowest))
        # No step of the job has a bound of its own that the arithmetic would have to hold.
        for step in self.jobs["shard"]["steps"]:
            with self.subTest(step=step.get("name")):
                self.assertNotIn("timeout-minutes", step)

    def test_the_slowest_cells_job_leaves_a_fifth_of_the_bound(self):
        # Ticket 4c.4 (#163), AC1. The `cells` job downloads and loads the image as a shard
        # job does, then works on the run directories: 30.4 + 2 minutes with the slowest
        # image download seen on the amd64 class, 40.5 with the margin, hence 45. The
        # slowest `cells` job seen took 21.6 minutes (run 51354658844), 15.6 in run
        # 51751922004; the bound of 30 it had did not hold the slowest download.
        bound = self.jobs["cells"]["timeout-minutes"]
        slowest = self.slowest_cells_job()
        self.assertAlmostEqual(slowest, 32.4)
        self.assertLessEqual(slowest * self.MARGIN, bound)
        self.assertEqual(bound, self.bound(slowest))
        for step in self.jobs["cells"]["steps"]:
            with self.subTest(step=step.get("name")):
                self.assertNotIn("timeout-minutes", step)

    def test_the_image_artifact_is_kept_for_a_re_run_of_the_full_matrix_the_day_after(self):
        # Ticket 4c.4 (#163), AC1 and AC2. A job that starts after the image artifact
        # expired fails by design, and the artifact's retention is counted in whole days
        # from its upload. On the amd64 class with one runner of the pair out, the `full`
        # matrix at its slowest takes 10 shard jobs of 67.4 minutes and the `cells` job,
        # 11.8 hours from the image: inside one day. The retention holds one day more, so
        # that a re-run of the failed jobs started within a day of the image, even of every
        # shard at that pace, still starts each job on an image that is kept. It is the
        # smallest number of days that does: the repository is private, where an artifact's
        # storage is counted by its size and the time it is kept (the image is 258 MB).
        days = self.workflow["env"]["IMAGE_RETENTION_DAYS"]
        first_pass = self.slowest_first_pass()
        self.assertAlmostEqual(first_pass, 706.4)
        self.assertEqual(days, self.days_kept(first_pass))
        # The rule itself: a first pass of a whole day still fits in two, and a longer one not.
        self.assertEqual([self.days_kept(minutes) for minutes in (1, 1440, 1441)], [2, 2, 3])

    def test_the_expiry_check_passes_a_re_run_the_day_after_at_the_workflows_retention(self):
        # Ticket 4c.4 (#163), AC3. The check of each job that downloads the image, run with
        # the workflow's own retention: a job of a re-run that starts a day and a slowest
        # first pass after the image passes it, and names the retention; a job that starts
        # when the retention is over fails with the expiry, as before.
        days = self.workflow["env"]["IMAGE_RETENTION_DAYS"]
        late = self.DAY + round(self.slowest_first_pass() * 60)
        for job in ("shard", "cells"):
            with self.subTest(job=job, age=late):
                result, errors, made_at = self.image_age(job, late, IMAGE_RETENTION_DAYS=str(days))
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(errors, [])
                self.assertIn(f"made at {made_at} and kept {days} day(s)", result.stdout)
                self.assertIn(f"is {late // 3600} hours old", result.stdout)
            with self.subTest(job=job, age=days * self.DAY):
                result, errors, made_at = self.image_age(
                    job, days * self.DAY, IMAGE_RETENTION_DAYS=str(days)
                )
                self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(len(errors), 1, result.stdout + result.stderr)
                self.assertIn("has expired", errors[0])
                self.assertIn(f"kept {days} day", errors[0])
                self.assertIn("re-run all jobs", errors[0])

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
        # What a pull request shows for a skipped job is the expression as written, so its
        # text is the check's name: it is kept short (#98), one comparison of the label and
        # the two names. A dispatch has no label, and so takes the plain name.
        for job in plain:
            with self.subTest(job=job, shown="length"):
                self.assertLessEqual(len(self.jobs[job]["name"]), 110, self.jobs[job]["name"])
                self.assertNotIn("event_name", self.jobs[job]["name"])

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
            r"--ignorefile docker/Dockerfile\.dockerignore -f docker/Dockerfile -t \"\$\{IMAGE\}\"",
        )

    def test_the_inputs_are_checked_before_they_are_used(self):
        # A dispatch's inputs are data: the first script checks their form, and that the
        # class asked for is the architecture of the runner the job landed on.
        steps = self.jobs["build"]["steps"]
        check = self.step("build", r"\$\{RUNNER_ARCH\}")
        self.assertLess(steps.index(check), steps.index(self.step("build", r"buildah build\b")))
        for pattern in (
            r'"\$\{MATRIX\}" =~ \^\[a-z\]\[a-z0-9-\]\{0,31\}\$',
            r'"\$\{SHARDS_INPUT\}" =~ \^\[1-9\]\[0-9\]\{0,2\}\$',
            r'"\$\{COMMIT\}" =~ \^\[0-9a-f\]\{40\}\$',
            r"arm64-ARM64\|amd64-X64\)",
        ):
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
                self.assertRegex(
                    scripts(self.jobs["build"]),
                    rf'echo "{name}=\$\{{\w+\}}" >> "\$\{{GITHUB_OUTPUT\}}"',
                )
        shard = self.jobs["shard"]
        self.assertEqual(
            shard["strategy"]["matrix"]["shard"], "${{ fromJSON(needs.build.outputs.shard_list) }}"
        )
        self.assertIs(shard["strategy"]["fail-fast"], False)
        self.assertEqual(shard["env"]["SHARD"], "${{ matrix.shard }}")
        self.assertEqual(shard["env"]["SHARDS"], "${{ needs.build.outputs.shards }}")
        self.assertNotRegex(self.text, r"--shard \S*\d|shard: \[")

    def test_each_shard_runs_the_matrix_in_allinone_on_the_one_image(self):
        # One image for every shard: `build` pushes it to an artifact, and each later job
        # loads it and stops unless its id is the one `build` read. The harness gets the
        # commit, that image id and the execution's one prefix.
        push = self.step("build", r"buildah push\b")
        self.assertRegex(
            push["run"],
            r'sudo buildah push --storage-driver vfs "\$\{IMAGE\}" '
            r'"oci-archive:\$\{RUNNER_TEMP\}/eoa-app\.tar"',
        )
        image = "eoa-app-${{ env.COMMIT }}-${{ env.ARCH }}"
        self.assertEqual(self.step("build", r"^actions/upload-artifact@")["with"]["name"], image)
        for name in ("shard", "cells"):
            with self.subTest(job=name):
                job = self.jobs[name]
                downloads = [
                    step
                    for step in job["steps"]
                    if step.get("uses", "").startswith("actions/download-artifact@")
                    and step["with"].get("name") == image
                ]
                self.assertEqual(len(downloads), 1)
                load = self.step(name, r"buildah pull\b")
                self.assertRegex(
                    load["run"],
                    r"sudo buildah pull --storage-driver vfs "
                    r'"oci-archive:\$\{RUNNER_TEMP\}/image/eoa-app\.tar"',
                )
                self.assertRegex(
                    load["run"],
                    r'"\$\{loaded\}" != "\$\{EOA_IMAGE_ID\}"[^\n]*\n'
                    r"\s*echo \"::error::[^\n]*\n\s*exit 1\b",
                )
                self.assertEqual(job["env"]["EOA_IMAGE_ID"], "${{ needs.build.outputs.image_id }}")
                self.assertEqual(job["env"]["EOA_RUN_PREFIX"], "${{ needs.build.outputs.prefix }}")
        run = self.step("shard", r"\ballinone matrix\b")
        self.assertEqual(run["id"], "run")
        self.assertRegex(
            run["run"],
            r"sudo buildah run --isolation chroot --storage-driver vfs "
            r"--user 10001:10001\b",
        )
        self.assertRegex(
            run["run"],
            r'/app/docker/entrypoint\.sh allinone matrix "\$\{MATRIX\}" '
            r'--shard "\$\{SHARD\}/\$\{SHARDS\}"\s*$',
        )
        for variable in (
            'EOA_GIT_SHA="${COMMIT}"',
            'EOA_IMAGE_ID="${EOA_IMAGE_ID}"',
            'EOA_RUN_PREFIX="${EOA_RUN_PREFIX}"',
            "EOA_HARNESS_ROOT=/tmp/eoa-harness",
        ):
            with self.subTest(variable=variable):
                self.assertIn(variable, run["run"])
        self.assertNotIn("if", run)

    def test_a_shard_uploads_its_runs_named_with_matrix_commit_architecture_and_shard(self):
        # AC2: the artifact of shard 3 of 8 of the label run, and of a dispatched one. Its
        # run directories lie in one directory named for the shard, so the artifacts of all
        # shards unpack side by side and no shard's directory lands on another's.
        steps = self.jobs["shard"]["steps"]
        # Ticket 3b.1 (#102): they leave the container as an archive whose digest is checked,
        # never as a tar stream extracted from a live pipe (`CopyOutOfTheContainer`, below).
        collect = self.step("shard", r"\bsha256sum\b")
        self.assertNotRegex(collect["run"], r"-cf -|\|\s*tar\b")
        self.assertEqual(collect["env"]["RUNS_DIR"], "/tmp/eoa-harness/experiments/runs")
        self.assertEqual(
            self.render(collect["env"]["DEST"], labeled("matrix"), matrix={"shard": 3}),
            "/tmp/runner/upload/shard-3of8",
        )
        upload = self.step("shard", r"^actions/upload-artifact@")
        self.assertEqual(upload["with"]["path"], "${{ runner.temp }}/upload")
        self.assertEqual(upload["with"]["if-no-files-found"], "error")
        self.assertEqual(
            self.render(upload["with"]["name"], labeled("matrix"), matrix={"shard": 3}),
            f"baseline-{HEAD}-arm64-shard-3of8",
        )
        self.assertEqual(
            self.render(upload["with"]["name"], dispatched("amd64", "smoke"), matrix={"shard": 1}),
            f"smoke-{HEAD}-amd64-shard-1of8",
        )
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
                self.assertEqual(
                    bool(_evaluate(cells["if"].strip("${} "), labeled("matrix")[0], **contexts)),
                    runs,
                )
        download = [step for step in cells["steps"] if "pattern" in step.get("with", {})]
        self.assertEqual(len(download), 1)
        self.assertEqual(
            self.render(download[0]["with"]["pattern"], labeled("matrix")),
            f"baseline-{HEAD}-arm64-shard-*",
        )
        # Each artifact holds one directory named for its shard, so unpacked into one
        # directory the shards stay apart, whether one artifact matches or several (the
        # action unpacks a lone match without a directory of its own unless merged).
        self.assertIs(download[0]["with"]["merge-multiple"], True)
        self.assertEqual(download[0]["with"]["path"], "${{ runner.temp }}/shards")
        script = scripts(cells)
        self.assertRegex(
            script,
            r'(?m) python -m eoa\.harness list "\$\{MATRIX\}" '
            r'--prefix "\$\{EOA_RUN_PREFIX\}"$',
        )
        self.assertRegex(script, r"\bdiff \S+expected\S+ \S+made\S+")
        self.assertRegex(
            script,
            r"-- python -m eoa\.checker aggregate /tmp/eoa-cells/runs "
            r"/tmp/cells\.csv",
        )
        self.assertRegex(script, r'-v cells="\$\{CELLS\}" -v runs="\$\{RUNS\}"')
        self.assertNotRegex(script, r"cells-\S*\.csv")
        for name in ("CELLS", "RUNS", "TOTAL_RUNS"):
            with self.subTest(variable=name):
                self.assertEqual(
                    cells["env"][name], f"${{{{ needs.build.outputs.{name.lower()} }}}}"
                )
        steps = cells["steps"]
        order = [download[0]] + [
            self.step("cells", pattern)
            for pattern in (
                r"uploaded by",
                r"eoa\.harness list\b",
                r"eoa\.checker aggregate\b",
                r'-v cells="',
                r"^actions/upload-artifact@",
            )
        ]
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
                ["bash", "-c", script],
                capture_output=True,
                text=True,
                check=False,
                env={"PATH": os.environ["PATH"], "RUNNER_TEMP": temp},
            )
            made = {
                path.name: (path / "verdict.json").read_text(encoding="utf-8")
                for path in Path(temp, "runs").glob("*")
                if path.is_dir()
            }
        return result, made

    def test_the_runs_of_all_shards_are_put_side_by_side(self):
        result, made = self.gather(
            {"shard-1of2": ["p-cell-a-0", "p-cell-b-1"], "shard-2of2": ["p-cell-a-1", "p-cell-b-0"]}
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(
            made,
            {
                "p-cell-a-0": "shard-1of2",
                "p-cell-b-1": "shard-1of2",
                "p-cell-a-1": "shard-2of2",
                "p-cell-b-0": "shard-2of2",
            },
        )
        # A lone shard, and no shard at all: the step gathers what there is, and the check
        # against the matrix's own list of runs, the next step, judges it.
        result, made = self.gather({"shard-1of1": ["p-cell-a-0"]})
        self.assertEqual(
            (result.returncode, made),
            (0, {"p-cell-a-0": "shard-1of1"}),
            result.stdout + result.stderr,
        )
        result, made = self.gather({})
        self.assertEqual((result.returncode, made), (0, {}), result.stdout + result.stderr)

    def test_a_run_directory_uploaded_by_two_shards_fails_the_cells_job(self):
        # Two shards that both made one run are a partition gone wrong: merged into one
        # directory, one copy would silently replace the other and the count of run
        # directories would still be the matrix's. The step fails, names the run directory
        # and both shards, and gathers nothing for the aggregate.
        result, made = self.gather(
            {
                "shard-1of3": ["p-cell-a-0", "p-cell-b-1"],
                "shard-2of3": ["p-cell-a-1"],
                "shard-3of3": ["p-cell-b-1", "p-cell-b-0"],
            }
        )
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        errors = [line for line in result.stdout.splitlines() if line.startswith("::error::")]
        self.assertEqual(len(errors), 1, result.stdout + result.stderr)
        for part in ("p-cell-b-1", "shard-1of3", "shard-3of3"):
            with self.subTest(part=part):
                self.assertIn(part, errors[0])
        self.assertNotIn("shard-2of3", errors[0])
        self.assertEqual(made, {})

    def test_a_run_directory_uploaded_by_three_shards_is_named_once_with_all_three(self):
        # #98, AC11: the test above has two shards holding one run directory. With three,
        # the step still names the run directory in one error, with every shard that
        # uploaded it and their count, and gathers nothing.
        result, made = self.gather(
            {
                "shard-1of3": ["p-cell-a-0", "p-cell-b-1"],
                "shard-2of3": ["p-cell-b-1"],
                "shard-3of3": ["p-cell-b-1", "p-cell-b-0"],
            }
        )
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        errors = [line for line in result.stdout.splitlines() if line.startswith("::error::")]
        self.assertEqual(len(errors), 1, result.stdout + result.stderr)
        self.assertIn("the run directory p-cell-b-1 was uploaded by 3 shards", errors[0])
        self.assertIn("shard-1of3 and shard-2of3 and shard-3of3", errors[0])
        self.assertEqual(made, {})

    def runs_check(self, runs, *, listed=None, cut="whole", **reader):
        """Run the `cells` step that checks the run directories of all shards against the
        runs of the matrix. `runs` is what the step before put side by side: {run
        directory: the text of its verdict.json, None for no file}. `listed` is what
        `eoa.harness list` prints in the image (default: those run directories), which is
        also the run count the build job read; `cut` is how the stand-in for `sudo` cuts
        what leaves the container, and `reader` the rest of that stand-in's environment
        (STAND_IN_WHOLE_FROM). Gives the step's result, its `::error::` lines, the
        commands it ran in the container and the commands that ran `python` there."""
        script = self.step("cells", r"eoa\.harness list\b")["run"]
        listed = sorted(runs) if listed is None else listed
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "container" / "tmp").mkdir(parents=True)
            for run, verdict in runs.items():
                directory = root / "runner" / "runs" / run
                directory.mkdir(parents=True)
                if verdict is not None:
                    (directory / "verdict.json").write_text(verdict, encoding="utf-8")
            result, calls, inside = run_step(
                script,
                root,
                cut=cut,
                MATRIX="baseline",
                EOA_RUN_PREFIX=PREFIX,
                TOTAL_RUNS=str(len(listed)),
                STAND_IN_LIST="".join(f"{run}\n" for run in listed),
                STAND_IN_ROOT=str(root / "container"),
                **reader,
            )
        errors = [line for line in result.stdout.splitlines() if line.startswith("::error::")]
        return result, errors, [call[len(BUILDAH_RUN) :] for call in calls], inside

    RUNS: ClassVar[dict[str, str | None]] = {
        f"{PREFIX}-w1-sync-none-none-s000": "{}\n",
        f"{PREFIX}-w1-sync-none-T4-s000": "{}\n",
        f"{PREFIX}-w1-exit-none-T5-s000": "{}\n",
    }

    def test_the_run_list_of_the_matrix_leaves_the_container_with_its_digest_checked(self):
        # #98, AC11: the whole matrix's run list was the last file to leave a working
        # container on a live pipe (`buildah run ... list | sort`). It now leaves as every
        # other file does: written to a file in the container, whose SHA-256 is computed
        # there, and used only when the file on the runner has the same SHA-256.
        result, errors, commands, inside = self.runs_check(self.RUNS)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(errors, [])
        self.assertEqual([command.split()[0] for command in commands], ["sh", "sha256sum", "cat"])
        self.assertEqual(inside, [f"python -m eoa.harness list baseline --prefix {PREFIX}"])
        listed = commands[1].split()[1]
        self.assertEqual(commands[2], f"cat {listed}")
        self.assertIn(f" to-file {listed} python -m eoa.harness list ", commands[0])
        digests = DIGEST.findall(result.stdout)
        self.assertEqual(len(digests), 2, result.stdout)
        self.assertEqual(len(set(digests)), 1, result.stdout)
        self.assertIn("3 run directories, the runs of the matrix baseline", result.stdout)

    def test_a_run_list_of_the_matrix_cut_short_fails_the_cells_job_on_its_digest(self):
        # #98, AC11: cut at the end of a line, the list is a shorter list of whole run ids;
        # cut inside its last line, it has every line, the last one shorter. Neither is
        # judged by its lines or compared with the run directories: the digests differ,
        # and the step fails with both. A cut or empty digest line is no digest.
        for cut in ("line", "inside"):
            with self.subTest(cut=cut):
                result, errors, _, _ = self.runs_check(self.RUNS, cut=cut)
                self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(len(errors), 1, result.stdout + result.stderr)
                self.assertIn("incomplete copy", errors[0])
                self.assertEqual(len(set(DIGEST.findall(errors[0]))), 2, errors[0])
        for cut in ("digest", "empty"):
            with self.subTest(cut=cut):
                result, errors, commands, _ = self.runs_check(self.RUNS, cut=cut)
                self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(len(errors), 1, result.stdout + result.stderr)
                self.assertIn("incomplete copy", errors[0])
                self.assertFalse([each for each in commands if each.startswith("cat ")])

    def test_a_short_run_list_of_the_matrix_is_read_again_within_the_stated_reads(self):
        # #154, AC1: the `cells` job's run list leaves the container through the function
        # of the copy steps, so a short copy of it is read again too: used once it is
        # whole, with a warning that names the file and the reads, and refused, with the
        # error of before, when every one of the stated reads is short.
        reads = copy_reads(self.step("cells", r"eoa\.harness list\b")["run"])
        result, errors, commands, _ = self.runs_check(
            self.RUNS, cut="nothing", STAND_IN_WHOLE_FROM="2"
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(errors, [])
        self.assertEqual(len([each for each in commands if each.startswith("cat ")]), 2)
        self.assertIn("3 run directories, the runs of the matrix baseline", result.stdout)
        warnings = [line for line in result.stdout.splitlines() if line.startswith("::warning::")]
        self.assertEqual(len(warnings), 1, result.stdout)
        self.assertIn("short copy of /tmp/eoa-runs.txt", warnings[0])
        self.assertIn(f"whole at read 2 of {reads}", warnings[0])
        result, errors, commands, _ = self.runs_check(self.RUNS, cut="nothing")
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(len(errors), 1, result.stdout + result.stderr)
        self.assertIn("incomplete copy: /tmp/eoa-runs.txt is sha256 ", errors[0])
        self.assertIn(", where 0 bytes arrived: it is not used", errors[0])
        self.assertEqual(len([each for each in commands if each.startswith("cat ")]), reads)

    def test_run_directories_that_are_not_the_runs_of_the_matrix_fail_the_cells_job(self):
        first, second, third = sorted(self.RUNS)
        absent = f"{PREFIX}-w1-async-none-T3-s000"
        for runs, listed in (
            ({first: "{}\n", third: "{}\n"}, [first, second, third]),
            (self.RUNS, [first, third]),
            (self.RUNS, [first, third, absent]),
            ({}, [first, second, third]),
        ):
            with self.subTest(runs=sorted(runs), listed=listed):
                result, errors, _, _ = self.runs_check(runs, listed=listed)
                self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(len(errors), 1, result.stdout + result.stderr)
                self.assertIn("are not the runs of the matrix: no cells.csv", errors[0])

    def test_a_run_directory_without_a_verdict_fails_the_cells_job_by_a_check_of_its_own(self):
        # #98, AC11: the step counted run directories, with or without a verdict.json, and
        # was sound only because `eoa.checker aggregate`, two steps later, ends with 2 on a
        # run directory without one. The step now looks itself: a run directory of the
        # matrix that holds no verdict.json, or an empty one (a harness killed between
        # opening the file and writing it), is no result. The step names each and fails.
        first, second, third = sorted(self.RUNS)
        for verdicts, named in (
            ({second: None}, [second]),
            ({second: ""}, [second]),
            ({first: "", third: None}, [first, third]),
        ):
            with self.subTest(verdicts=verdicts):
                result, errors, _, _ = self.runs_check({**self.RUNS, **verdicts})
                self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(len(errors), 1, result.stdout + result.stderr)
                self.assertIn("no verdict.json, or an empty one", errors[0])
                self.assertIn("no cells.csv", errors[0])
                for run in self.RUNS:
                    self.assertEqual(run in errors[0], run in named, errors[0])

    def test_cells_csv_is_uploaded_named_with_matrix_commit_and_architecture(self):
        upload = self.step("cells", r"^actions/upload-artifact@")
        self.assertEqual(
            self.render(upload["with"]["name"], labeled("matrix")), f"baseline-{HEAD}-arm64-cells"
        )
        self.assertEqual(
            self.render(upload["with"]["name"], dispatched("amd64", "smoke")),
            f"smoke-{HEAD}-amd64-cells",
        )
        self.assertEqual(upload["with"]["path"], "${{ runner.temp }}/cells/cells.csv")
        self.assertEqual(upload["with"]["if-no-files-found"], "error")
        # Published only when every step before passed.
        self.assertNotIn("if", upload)

    CELLS_CSV = (
        "workload,durability,fix,fault,runs,failed_runs,duplicates\n"
        "w1,sync,none,none,30,0,0\n"
        "w1,sync,none,T4,30,2,7\n"
    )

    def aggregate(self, cut="whole", **reader):
        """Run the `cells` step that aggregates the runs and takes cells.csv out of the
        working container, where `eoa.checker aggregate` writes `CELLS_CSV`, with `cut` as
        the stand-in for `sudo` cuts what leaves the container and `reader` the rest of
        that stand-in's environment (STAND_IN_WHOLE_FROM). Gives the step's result,
        the cells.csv it left where the upload step reads it (None: no file) and the
        commands that ran `python` in the container."""
        script = self.step("cells", r"eoa\.checker aggregate\b")["run"]
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "container" / "tmp").mkdir(parents=True)
            result, _, inside = run_step(
                script,
                root,
                cut=cut,
                STAND_IN_CELLS=self.CELLS_CSV,
                STAND_IN_ROOT=str(root / "container"),
                **reader,
            )
            published = root / "runner" / "cells" / "cells.csv"
            cells = published.read_text(encoding="utf-8") if published.exists() else None
        return result, cells, inside

    def test_cells_csv_leaves_the_container_with_its_digest_checked(self):
        # Ticket 3b.1 (#102): cells.csv is the artifact the result is read from. It is a
        # file in the container, whose SHA-256 is computed there, and the file on the runner
        # must have the same SHA-256 before it lies where the upload step reads it.
        result, cells, inside = self.aggregate()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(cells, self.CELLS_CSV)
        self.assertEqual(
            inside, ["python -m eoa.checker aggregate /tmp/eoa-cells/runs /tmp/cells.csv"]
        )
        digests = DIGEST.findall(result.stdout)
        self.assertEqual(len(digests), 2, result.stdout)
        self.assertEqual(len(set(digests)), 1, result.stdout)
        self.assertIn(self.CELLS_CSV, result.stdout)

    def test_a_short_cells_csv_is_read_again_and_published_only_once_it_is_whole(self):
        # #154, AC1: cells.csv leaves the container through the function of the copy steps.
        # Cut after the fifth field of its last row, which the rows check would pass, it is
        # read again and published whole, with a warning that names it and the reads; short
        # at every one of the stated reads, it is not published.
        reads = copy_reads(self.step("cells", r"eoa\.checker aggregate\b")["run"])
        result, cells, _ = self.aggregate("field", STAND_IN_WHOLE_FROM=str(reads))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(cells, self.CELLS_CSV)
        warnings = [line for line in result.stdout.splitlines() if line.startswith("::warning::")]
        self.assertEqual(len(warnings), 1, result.stdout)
        self.assertIn("short copy of /tmp/cells.csv", warnings[0])
        self.assertIn(f"whole at read {reads} of {reads}", warnings[0])
        result, cells, _ = self.aggregate("field")
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIsNone(cells)
        self.assertEqual(
            re.findall(r"(?m)^cells\.csv on the runner, read ([0-9]+) of", result.stdout),
            [str(read) for read in range(1, reads + 1)],
        )

    def test_a_cells_csv_cut_short_fails_the_job_and_is_not_published(self):
        # A cells.csv cut after a whole row has a row too few, which the rows check sees;
        # cut after the fifth field of its last row it has every row and every `runs`
        # value, and the rows check passes it (shown below, on the step's own script). The
        # digests differ in both: the step fails with both in its message and leaves no
        # cells.csv for the upload. A cut or empty digest line is no digest.
        for cut in ("line", "field"):
            with self.subTest(cut=cut):
                result, cells, _ = self.aggregate(cut)
                self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
                errors = [
                    line for line in result.stdout.splitlines() if line.startswith("::error::")
                ]
                self.assertEqual(len(errors), 1, result.stdout + result.stderr)
                self.assertIn("incomplete copy", errors[0])
                self.assertEqual(len(set(DIGEST.findall(errors[0]))), 2, errors[0])
                self.assertIsNone(cells)
        for cut in ("digest", "empty"):
            with self.subTest(cut=cut):
                result, cells, _ = self.aggregate(cut)
                self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn("::error::incomplete copy", result.stdout)
                self.assertIsNone(cells)
        rows = self.step("cells", r'-v cells="')["run"]
        with tempfile.TemporaryDirectory() as temp:
            Path(temp, "cells").mkdir()
            Path(temp, "cells", "cells.csv").write_text(
                self.CELLS_CSV[: self.CELLS_CSV.rindex(",2,7")], encoding="utf-8"
            )
            passed = subprocess.run(
                ["bash", "-c", rows],
                capture_output=True,
                text=True,
                check=False,
                env={"PATH": os.environ["PATH"], "RUNNER_TEMP": temp, "CELLS": "2", "RUNS": "30"},
            )
        self.assertEqual(passed.returncode, 0, passed.stdout + passed.stderr)

    SHOWN: ClassVar[dict[str, object]] = {
        "file": "/app/experiments/matrix.yaml",
        "sha256": "b" * 64,
        "name": "baseline",
        "runs": 30,
        "shards": 8,
        "cells": [f"sync/none/T{cell}" for cell in range(18)],
        "total_runs": 540,
        "expect": {},
    }

    def plan(self, cut="whole"):
        """Run the `build` step that reads the matrix in the image, where `eoa.harness show`
        prints `SHOWN`, with `cut` as the stand-in for `sudo` cuts what leaves the
        container. Gives the step's result and the outputs it wrote."""
        script = self.step("build", r"python -m eoa\.harness show\b")["run"]
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            written = root / "output"
            result, _, _ = run_step(
                script,
                root,
                cut=cut,
                IMAGE=f"localhost/eoa-app:{HEAD}",
                MATRIX="baseline",
                SHARDS_INPUT="",
                GITHUB_OUTPUT=str(written),
                STAND_IN_SHOWN=json.dumps(self.SHOWN) + "\n",
            )
            lines = written.read_text(encoding="utf-8").splitlines() if written.exists() else []
        return result, dict(line.split("=", 1) for line in lines)

    def test_the_numbers_of_the_matrix_cut_short_fail_the_build_job(self):
        # The shard count, the runs per cell, the cell count and the run count leave the
        # working container on one line of standard output. Cut inside its last number, the
        # line still holds four numbers, with 54 runs for 540: so the line ends with a word
        # after the numbers, and a line without that whole word fails the step, which then
        # writes no output.
        result, outputs = self.plan()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(
            [outputs[name] for name in ("shards", "runs", "cells", "total_runs")],
            ["8", "30", "18", "540"],
        )
        for cut in ("number", "word"):
            with self.subTest(cut=cut):
                result, outputs = self.plan(cut)
                self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(
                    len(
                        [
                            line
                            for line in result.stdout.splitlines()
                            if line.startswith("::error::")
                        ]
                    ),
                    1,
                    result.stdout + result.stderr,
                )
                self.assertEqual(outputs, {})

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
                self.assertNotRegex(
                    script,
                    r"buildah[^\n]*(--volume\b|--mount\b|\s-v\s)"
                    r"|--cap-add|--privileged|--security-opt",
                )
                self.assertNotRegex(script, r"\b(docker|podman)[ -]compose\b|\bmake \w")
            for step in job["steps"]:
                if "run" in step:
                    with self.subTest(job=name, step=step["name"]):
                        self.assertIn("set -euo pipefail", step["run"])

    def test_third_party_actions_are_pinned_by_commit(self):
        uses = [
            step["uses"] for job in self.jobs.values() for step in job["steps"] if "uses" in step
        ]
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
        groups = [
            render(block["group"], github, inputs=inputs)
            for github, inputs in (
                labeled("matrix"),
                labeled("bug"),
                labeled("docs"),
                dispatched(),
                dispatched("amd64"),
                dispatched("arm64", "smoke"),
                dispatched("amd64", "smoke"),
            )
        ]
        self.assertEqual(len(set(groups)), len(groups), groups)
        self.assertEqual(
            groups[0], render(block["group"], *labeled("matrix")[:1], inputs=labeled("matrix")[1])
        )

    def test_a_group_holds_the_runs_of_one_matrix_class_and_shard_count(self):
        # #98. A group holds one run that runs and one that waits: a third run that enters
        # it takes the place of the one that waits, which GitHub cancels, also with
        # `cancel-in-progress: false`. So a group must hold only runs of which the later
        # stands for the earlier. Three dispatches of one matrix, class and shard count on
        # one branch are that, and hold one group; so are three `matrix` label runs of one
        # pull request.
        group = self.workflow["concurrency"]["group"]

        def of(event):
            return render(group, event[0], inputs=event[1])

        same = [of(dispatched("amd64", "smoke", "2")) for _ in range(3)]
        self.assertEqual(len(set(same)), 1, same)
        self.assertEqual(len({of(labeled("matrix")) for _ in range(3)}), 1)
        # A dispatch with another shard count is another execution of the matrix, not a
        # later form of the same one: the shard count is part of the group, so three
        # dispatches that differ in it alone hold three groups, and none of them is
        # cancelled while it waits. An empty count, the matrix file's, is one more.
        counts = [of(dispatched("amd64", "smoke", shards)) for shards in ("", "2", "4", "15")]
        self.assertEqual(len(set(counts)), len(counts), counts)
        for shards, name in zip(("", "2", "4", "15"), counts, strict=True):
            with self.subTest(shards=shards):
                self.assertTrue(name.endswith(f"-smoke-amd64-{shards}"), name)
        # The count sets no group apart from a label run's, which names no input.
        self.assertNotIn(of(labeled("matrix")), counts)
        self.assertEqual(of(labeled("matrix")), "matrix-93-matrix")

    IMAGE_AGE = r"\$\{IMAGE_MADE\}"
    DAY = 86400

    def image_age(self, job, age, **env):
        """Run the step of `job` that checks the age of the image artifact, `age` seconds
        after the build job noted the time it made it. Gives the step's result, its
        `::error::` lines and that time as the build job wrote it."""
        script = self.step(job, self.IMAGE_AGE)["run"]
        made = int(time.time()) - age
        made_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(made))
        result = subprocess.run(
            ["bash", "-c", script],
            capture_output=True,
            text=True,
            check=False,
            env={
                "PATH": os.environ["PATH"],
                "IMAGE_MADE": str(made),
                "IMAGE_MADE_AT": made_at,
                "IMAGE_RETENTION_DAYS": "1",
                **env,
            },
        )
        errors = [line for line in result.stdout.splitlines() if line.startswith("::error::")]
        return result, errors, made_at

    def test_a_job_that_starts_after_the_image_artifact_expired_fails_naming_the_expiry(self):
        # #98, AC3. The image artifact is kept IMAGE_RETENTION_DAYS; a shard re-run later
        # than that found no artifact, and failed at the download with no hint of the cause.
        # Each job that downloads the image first compares its age with the retention, from
        # the time the build job noted before it uploaded it, and fails with the expiry:
        # when the image was made, how long it is kept, and what to re-run.
        for job in ("shard", "cells"):
            for age in (self.DAY, self.DAY + 5, 3 * self.DAY):
                with self.subTest(job=job, age=age):
                    result, errors, made_at = self.image_age(job, age)
                    self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
                    self.assertEqual(len(errors), 1, result.stdout + result.stderr)
                    for part in (
                        "the image artifact",
                        "has expired",
                        f"at {made_at}",
                        "kept 1 day",
                        f"{age // 3600} hours",
                        "re-run all jobs",
                    ):
                        self.assertIn(part, errors[0])
            for age, days in ((0, "1"), (self.DAY - 600, "1"), (2 * self.DAY, "3")):
                with self.subTest(job=job, age=age, days=days):
                    result, errors, made_at = self.image_age(job, age, IMAGE_RETENTION_DAYS=days)
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    self.assertEqual(errors, [])
                    self.assertIn(made_at, result.stdout)

    def test_an_image_artifact_made_later_than_this_runners_clock_fails_the_job(self):
        # #98, AC6. The age is this runner's clock less the time the build job's runner
        # noted. A checking runner whose clock is behind gives a negative age, which is less
        # than any retention: the check passed, also on an artifact that had gone. A negative
        # age tells nothing of the expiry: the job fails and names it, in seconds.
        for job in ("shard", "cells"):
            for behind in (600, 2 * self.DAY):
                with self.subTest(job=job, behind=behind):
                    result, errors, made_at = self.image_age(job, -behind)
                    self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
                    self.assertEqual(len(errors), 1, result.stdout + result.stderr)
                    self.assertIn("negative", errors[0])
                    # The step reads the clock a moment after the test did.
                    self.assertRegex(errors[0], rf"-({behind}|{behind - 1}|{behind - 2}) seconds")
                    self.assertIn(f"at {made_at}", errors[0])
                    self.assertIn("clock", errors[0])
                    self.assertNotIn("has expired", errors[0])
                    self.assertNotIn("hours old", result.stdout)

    def test_a_time_or_a_retention_that_is_none_fails_the_job_and_is_not_printed(self):
        # The job cannot tell whether the artifact is still there: it stops, and prints no
        # value it refuses.
        for name, value in (
            ("IMAGE_MADE", ""),
            ("IMAGE_MADE", "soon"),
            ("IMAGE_MADE", "0123"),
            ("IMAGE_MADE_AT", "$(id)"),
            ("IMAGE_MADE_AT", ""),
            ("IMAGE_RETENTION_DAYS", "0"),
            ("IMAGE_RETENTION_DAYS", "a day"),
        ):
            with self.subTest(name=name, value=value):
                result, errors, _ = self.image_age("shard", 60, **{name: value})
                self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(len(errors), 1, result.stdout + result.stderr)
                if value:
                    self.assertNotIn(value, result.stdout + result.stderr)

    def test_the_image_artifact_is_checked_for_its_age_before_it_is_downloaded(self):
        # One number says how long the artifact is kept: the upload and the check read it.
        days = self.workflow["env"]["IMAGE_RETENTION_DAYS"]
        self.assertIsInstance(days, int)
        self.assertTrue(1 <= days <= 90, days)
        upload = self.step("build", r"^actions/upload-artifact@")
        self.assertEqual(upload["with"]["retention-days"], "${{ env.IMAGE_RETENTION_DAYS }}")
        self.assertEqual(
            self.render(upload["with"]["retention-days"], labeled("matrix")), str(days)
        )
        # The build job notes the time before the upload, so the age a later job computes
        # is never less than the artifact's: no job passes the check on an artifact that
        # has gone.
        build = self.jobs["build"]["steps"]
        note = self.step("build", r"image_made=")
        self.assertLess(build.index(note), build.index(upload))
        for name in ("image_made", "image_made_at"):
            with self.subTest(output=name):
                self.assertEqual(
                    self.jobs["build"]["outputs"][name],
                    f"${{{{ steps.{note['id']}.outputs.{name} }}}}",
                )
        with tempfile.TemporaryDirectory() as temp:
            written = Path(temp, "output")
            before = int(time.time())
            result = subprocess.run(
                ["bash", "-c", note["run"]],
                capture_output=True,
                text=True,
                check=False,
                env={"PATH": os.environ["PATH"], "GITHUB_OUTPUT": str(written)},
            )
            after = int(time.time())
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            outputs = dict(
                line.split("=", 1) for line in written.read_text(encoding="utf-8").splitlines()
            )
        self.assertEqual(set(outputs), {"image_made", "image_made_at"})
        self.assertTrue(before <= int(outputs["image_made"]) <= after, outputs)
        self.assertEqual(
            outputs["image_made_at"],
            time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(int(outputs["image_made"]))),
        )
        # Each job that downloads the image checks its age first, with one script.
        image = "eoa-app-${{ env.COMMIT }}-${{ env.ARCH }}"
        checks = {}
        for name in ("shard", "cells"):
            with self.subTest(job=name):
                steps = self.jobs[name]["steps"]
                check = self.step(name, self.IMAGE_AGE)
                download = next(step for step in steps if step.get("with", {}).get("name") == image)
                self.assertLess(steps.index(check), steps.index(download))
                self.assertNotIn("if", check)
                self.assertEqual(
                    check["env"],
                    {
                        "IMAGE_MADE": "${{ needs.build.outputs.image_made }}",
                        "IMAGE_MADE_AT": "${{ needs.build.outputs.image_made_at }}",
                    },
                )
                checks[name] = check["run"]
        self.assertEqual(checks["shard"], checks["cells"])


# A stand-in for `sudo`, which a step calls as `sudo buildah run <options> <container> --
# <command>`: it does what the command would do in the working container, on the directory
# the test made (STAND_IN_ROOT stands for the container's root, when a step names a path of
# the container itself), and writes each call to STAND_IN_CALLS. `buildah copy` does nothing
# and `buildah from` names the container. STAND_IN_CUT cuts what leaves the container on
# standard output:
#   byte, member   the archive, inside a member, or at the start of its last member, where
#                  what is left still extracts without an error
#   digest, empty  the line of `sha256sum`, cut inside the digest, or with nothing left
#   line, field    a file that is no archive, cut at the end of its last line but one, or
#                  after the fifth field of its last line
#   inside         a file that is no archive, cut in the middle of its last line
#   nothing        any file, of which no byte arrives (eoa CI run 51725093959, #154)
# STAND_IN_WHOLE_FROM, when set, is the read of a file from which `cat` gives it whole: the
# reads before it are cut as STAND_IN_CUT says. Unset, every read is cut. The reads of a file
# are counted in STAND_IN_CALLS.
# A step that writes what a command prints to a file of the container does so with
# `sh -c ... to-file <file> <command>`: the stand-in puts that file under STAND_IN_ROOT too.
#   number, word   what `python -c` prints, cut before its last digit, or before its last
#                  character
# `tar`, `sh` and `python` run as they are; `python` is the stand-in below.
SUDO_STAND_IN = """\
#!{python}
import hashlib
import os
import re
import subprocess
import sys
import tarfile

args = sys.argv[1:]
with open(os.environ["STAND_IN_CALLS"], "a", encoding="utf-8") as calls:
    calls.write(" ".join(args) + "\\n")
if args[:2] == ["buildah", "copy"]:
    sys.exit(0)
if args[:2] == ["buildah", "from"]:
    print("eoa-app-working-container")
    sys.exit(0)
if args[:2] != ["buildah", "run"] or "--" not in args:
    sys.exit(f"stand-in: not a buildah run: {args}")
command = args[args.index("--") + 1:]
cut = os.environ["STAND_IN_CUT"]
root = os.environ.get("STAND_IN_ROOT", "")
if command[0] in ("tar", "sh"):
    if command[0] == "sh" and root and command[3:4] == ["to-file"]:
        command[4] = root + command[4]
    sys.exit(subprocess.run(command, check=False).returncode)
if command[0] == "python":
    done = subprocess.run(command, check=False, stdout=subprocess.PIPE, text=True)
    printed = done.stdout
    if command[1] == "-c" and cut == "number":
        printed = printed[: [found.start() for found in re.finditer(r"[0-9]", printed)][-1]]
    elif command[1] == "-c" and cut == "word":
        printed = printed.rstrip("\\n")[:-1]
    sys.stdout.write(printed)
    sys.exit(done.returncode)
if command[0] == "sha256sum":
    with open(root + command[1], "rb") as file:
        line = f"{hashlib.sha256(file.read()).hexdigest()}  {command[1]}\\n"
    sys.stdout.write({"digest": line[:40], "empty": ""}.get(cut, line))
elif command[0] == "cat":
    with open(root + command[1], "rb") as file:
        data = file.read()
    last = data.rstrip(b"\\n").rfind(b"\\n") + 1
    with open(os.environ["STAND_IN_CALLS"], encoding="utf-8") as calls:
        reads = sum(line.rstrip("\\n").endswith(" -- cat " + command[1]) for line in calls)
    if reads >= int(os.environ.get("STAND_IN_WHOLE_FROM", reads + 1)):
        cut = "whole"
    if cut == "nothing":
        data = b""
    elif command[1].endswith(".tar"):
        if cut == "byte":
            data = data[: len(data) // 2 + 7]
        elif cut == "member":
            with tarfile.open(command[1]) as archive:
                data = data[: archive.getmembers()[-1].offset]
    elif cut == "line":
        data = data[:last]
    elif cut == "inside":
        data = data[: last + (len(data) - last) // 2]
    elif cut == "field":
        data = data[:last] + b",".join(data[last:].split(b",")[:5])
    sys.stdout.buffer.write(data)
else:
    sys.exit(f"stand-in: no such command in the container: {command}")
"""

# A stand-in for the image's `python`, which the stand-in for `sudo` runs, also through `sh`:
# it writes each call to STAND_IN_INSIDE. `eoa.harness list` prints STAND_IN_LIST and
# `eoa.harness show` STAND_IN_SHOWN, `eoa.checker aggregate` writes STAND_IN_CELLS to the
# file it is given, and `-c` runs the program it is given.
PYTHON_STAND_IN = """\
#!{python}
import os
import subprocess
import sys

args = sys.argv[1:]
with open(os.environ["STAND_IN_INSIDE"], "a", encoding="utf-8") as calls:
    calls.write("python " + " ".join(args) + "\\n")
if args[:3] == ["-m", "eoa.harness", "list"]:
    sys.stdout.write(os.environ["STAND_IN_LIST"])
elif args[:3] == ["-m", "eoa.harness", "show"]:
    sys.stdout.write(os.environ["STAND_IN_SHOWN"])
elif args[:3] == ["-m", "eoa.checker", "aggregate"]:
    with open(os.environ["STAND_IN_ROOT"] + args[4], "w", encoding="utf-8") as cells:
        cells.write(os.environ["STAND_IN_CELLS"])
elif args[0] == "-c":
    sys.exit(subprocess.run([sys.executable, *args], check=False).returncode)
else:
    sys.exit(f"stand-in: no such python command in the container: {args}")
"""

# `sha256sum` for a host without it (macOS has `shasum`): the runner's side of the step.
SHA256SUM_STAND_IN = """\
#!{python}
import hashlib
import sys

with open(sys.argv[1], "rb") as file:
    print(f"{hashlib.sha256(file.read()).hexdigest()}  {sys.argv[1]}")
"""

BUILDAH_RUN = (
    "buildah run --isolation chroot --storage-driver vfs --user 10001:10001 "
    "eoa-app-working-container -- "
)
DIGEST = re.compile(r"\bsha256 ([0-9a-f]{64})\b")


def run_step(script, root, *, cut="whole", **env):
    """Run a step's own `script` with bash, the stand-ins first on its PATH.

    `root` is a directory of the test: the runner's RUNNER_TEMP is `root`/runner. `cut` is
    how the stand-in for `sudo` cuts what leaves the container, `env` the rest of the step's
    environment. The job's summary, GITHUB_STEP_SUMMARY, is the file `root`/summary, which
    is there only once the step wrote to it. Gives the step's result, the commands it ran
    through `sudo` and the commands that ran `python` in the container."""
    tools = root / "bin"
    tools.mkdir()
    stand_ins = {"sudo": SUDO_STAND_IN, "python": PYTHON_STAND_IN}
    if shutil.which("sha256sum") is None:
        stand_ins["sha256sum"] = SHA256SUM_STAND_IN
    for name, text in stand_ins.items():
        (tools / name).write_text(text.replace("{python}", sys.executable), encoding="utf-8")
        (tools / name).chmod(0o755)
    (root / "runner").mkdir(exist_ok=True)
    logs = {name: root / name for name in ("calls", "inside")}
    result = subprocess.run(
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        check=False,
        env={
            "PATH": f"{tools}{os.pathsep}{os.environ['PATH']}",
            "RUNNER_TEMP": str(root / "runner"),
            "GITHUB_STEP_SUMMARY": str(root / "summary"),
            "container": "eoa-app-working-container",
            "STAND_IN_CALLS": str(logs["calls"]),
            "STAND_IN_INSIDE": str(logs["inside"]),
            "STAND_IN_CUT": cut,
            **env,
        },
    )
    calls, inside = (
        log.read_text(encoding="utf-8").splitlines() if log.exists() else []
        for log in logs.values()
    )
    return result, calls, inside


def copy_reads(script):
    """The stated number of times a step's `script` reads a file out of the working
    container before it fails: the constant COPY_READS of its `checked_out`."""
    stated = re.findall(r"(?m)^ *local -r COPY_READS=([0-9]+)$", checked_out(script) or "")
    if len(stated) != 1:
        raise AssertionError(f"no one COPY_READS in the step's checked_out: {stated}")
    return int(stated[0])


def reads_of(calls, name):
    """How many of the `calls` a step ran through `sudo` read a file named `name` out of
    the working container with `cat`."""
    return len([call for call in calls if re.search(rf" -- cat \S*{re.escape(name)}$", call)])


def copy_out(
    script,
    runs,
    *,
    listed=None,
    outcome="success",
    cut="whole",
    aggregate=True,
    whole_from=None,
):
    """Run a copy step's own `script` with bash, against the stand-in for `sudo buildah run`.

    `runs` is what the shard left in the container: {run directory: whether it holds a
    verdict.json, or the text of that file, "" for an empty one}, with the shard's
    aggregate beside them unless `aggregate` is false. `listed`
    is what `eoa.harness list` prints for the shard (default: the run directories), `outcome`
    the outcome of the step that ran the shard, `cut` how the stand-in cuts what leaves the
    container, at every read of a file, or, with `whole_from`, at the reads before that one.
    Gives the step's result, what it left in the destination ({name: the files of
    a directory, None for a file}) and the commands it ran through `sudo`, then, each after
    `inside: `, the commands that ran `python` in the container, then, each after
    `summary: `, the lines the step wrote to the job's summary."""
    listed = sorted(runs) if listed is None else listed
    reader = {} if whole_from is None else {"STAND_IN_WHOLE_FROM": str(whole_from)}
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        source = root / "container" / "experiments" / "runs"
        source.mkdir(parents=True)
        for run, verdict in runs.items():
            (source / run).mkdir()
            (source / run / "config.json").write_text(run * 40, encoding="utf-8")
            if verdict is not False:
                text = "{}" if verdict is True else verdict
                (source / run / "verdict.json").write_text(text, encoding="utf-8")
        if aggregate:
            (source / f"{PREFIX}-cells-1of1.csv").write_text("workload\n", encoding="utf-8")
        destination = root / "runner" / "out"
        result, calls, inside = run_step(
            script,
            root,
            cut=cut,
            RUNS_DIR=str(source),
            DEST=str(destination),
            MATRIX="smoke",
            SHARD="1",
            SHARDS="1",
            EOA_RUN_PREFIX=PREFIX,
            RUN_OUTCOME=outcome,
            STAND_IN_LIST="".join(f"{run}\n" for run in listed),
            **reader,
        )
        copied = {
            path.name: sorted(file.name for file in path.iterdir()) if path.is_dir() else None
            for path in destination.glob("*")
        }
        written = root / "summary"
        summary = written.read_text(encoding="utf-8").splitlines() if written.exists() else []
    return (
        result,
        copied,
        calls + [f"inside: {call}" for call in inside] + [f"summary: {line}" for line in summary],
    )


def checked_out(script):
    """The text of the functions with which a step's `script` takes a file out of the
    working container, `in_container` and `checked_out`."""
    found = re.search(
        r"^in_container\(\) \{\n.*?^checked_out\(\) \{\n.*?^\}\n", script, re.MULTILINE | re.DOTALL
    )
    return found.group(0) if found else None


class CopyOutOfTheContainer:
    """Ticket 3b.1 (#102): the step that takes a shard's run directories and aggregate out of
    the buildah working container, in eoa CI's smoke job and in matrix.yml's shard job.

    On the Sprint 3 tip that step once extracted a tar stream that ended early (eoa CI run
    51277349520). So the archive is a file in the container, whose SHA-256 is computed
    there; what arrives on the runner is a file whose SHA-256 must be the same before
    anything is extracted (AC1); and the run directories that hold a verdict.json must be
    the runs `eoa.harness list` gives for the shard, with the shard's aggregate (AC2). Each
    test runs the workflow's own script against a stand-in for `sudo buildah run` (AC3).
    """

    RUNS: ClassVar[dict[str, bool]] = {
        f"{PREFIX}-w1-sync-none-none-s000": True,
        f"{PREFIX}-w1-sync-none-T4-s000": True,
        f"{PREFIX}-w1-exit-none-T5-s000": True,
    }
    COPIED: ClassVar[dict[str, list[str] | None]] = {
        **{run: ["config.json", "verdict.json"] for run in RUNS},
        f"{PREFIX}-cells-1of1.csv": None,
    }

    def copy_step(self):
        steps = [
            step
            for job in self.workflow["jobs"].values()
            for step in job["steps"]
            if re.fullmatch(r"Copy the .* out of the container", step.get("name", ""))
        ]
        self.assertEqual(len(steps), 1)
        return steps[0]

    def errors(self, result):
        return [line for line in result.stdout.splitlines() if line.startswith("::error::")]

    def test_a_whole_archive_is_extracted_once_its_digest_on_the_runner_is_the_containers(self):
        # AC1, AC3: the archive is written to a file in the container and its SHA-256 read
        # there, before its bytes leave; the step prints both digests.
        result, copied, calls = copy_out(self.copy_step()["run"], self.RUNS)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(copied, self.COPIED)
        self.assertEqual(self.errors(result), [])
        # Two files leave the container, the archive and the run list: for each, the digest
        # in the container and the digest on the runner, which are equal.
        digests = DIGEST.findall(result.stdout)
        self.assertEqual(len(digests), 4, result.stdout)
        self.assertEqual(digests[0::2], digests[1::2], result.stdout)
        self.assertEqual(len(set(digests)), 2, result.stdout)
        inside = [call[len("inside: ") :] for call in calls if call.startswith("inside: ")]
        calls = [call for call in calls if not call.startswith("inside: ")]
        for call in calls:
            with self.subTest(call=call):
                self.assertTrue(call.startswith(BUILDAH_RUN), call)
        commands = [call[len(BUILDAH_RUN) :] for call in calls]
        self.assertEqual(
            [command.split()[0] for command in commands],
            ["tar", "sha256sum", "cat", "sh", "sha256sum", "cat"],
        )
        archive = commands[1].split()[1]
        self.assertRegex(commands[0], rf"^tar -C \S+/experiments/runs -cf {re.escape(archive)} \.$")
        self.assertEqual(commands[2], f"cat {archive}")
        # AC2: the runs the shard was to make, from the harness in the image, written to a
        # file in the container, beside the archive, and taken out as the archive is.
        self.assertEqual(
            inside, [f"python -m eoa.harness list smoke --shard 1/1 --prefix {PREFIX}"]
        )
        listed = commands[4].split()[1]
        self.assertEqual(
            (Path(listed).parent, commands[5]), (Path(archive).parent, f"cat {listed}")
        )
        self.assertNotEqual(listed, archive)

    def test_an_archive_cut_short_fails_the_step_before_anything_is_extracted(self):
        # AC3: a stream cut inside a member, which tar refuses by itself, and one cut at a
        # member boundary, which tar extracts without an error. AC1: the step fails on the
        # digests, names both, and extracts nothing, whatever the shard's own outcome.
        for cut in ("byte", "member"):
            for outcome in ("success", "failure"):
                with self.subTest(cut=cut, outcome=outcome):
                    result, copied, _ = copy_out(
                        self.copy_step()["run"], self.RUNS, cut=cut, outcome=outcome
                    )
                    self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
                    errors = self.errors(result)
                    self.assertEqual(len(errors), 1, result.stdout + result.stderr)
                    self.assertIn("incomplete copy", errors[0])
                    self.assertEqual(len(set(DIGEST.findall(errors[0]))), 2, errors[0])
                    self.assertEqual(copied, {})

    def test_a_digest_line_cut_short_fails_the_step(self):
        # The digest leaves the container on standard output too: a line that holds no whole
        # digest is no digest, and nothing is compared with it or extracted.
        result, copied, _ = copy_out(self.copy_step()["run"], self.RUNS, cut="digest")
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(len(self.errors(result)), 1, result.stdout + result.stderr)
        self.assertEqual(copied, {})

    def test_an_empty_digest_line_fails_the_step(self):
        # Standard output that ended before `sha256sum` printed anything: no digest, so no
        # byte is copied, whatever the shard's own outcome.
        for outcome in ("success", "failure"):
            with self.subTest(outcome=outcome):
                result, copied, calls = copy_out(
                    self.copy_step()["run"], self.RUNS, cut="empty", outcome=outcome
                )
                self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
                errors = self.errors(result)
                self.assertEqual(len(errors), 1, result.stdout + result.stderr)
                self.assertIn("incomplete copy", errors[0])
                self.assertEqual(copied, {})
                self.assertFalse([call for call in calls if " -- cat " in call], calls)

    def test_a_run_list_cut_short_fails_the_step_after_any_shard(self):
        # The run list leaves the container on standard output too. Cut at the end of a
        # line it is a shorter list of whole run ids: after a shard that failed, the warning
        # would name fewer missing runs than there are. So the list is a file in the
        # container, taken out as the archive is: a difference of the digests fails the
        # step, with both in the message, and no run is called missing or made.
        first, second, third = sorted(self.RUNS)
        script = self.copy_step()["run"]
        for runs, outcome, aggregate in (
            (self.RUNS, "success", True),
            ({first: True, second: False}, "failure", False),
        ):
            with self.subTest(outcome=outcome):
                result, _, _ = copy_out(
                    script,
                    runs,
                    listed=[first, second, third],
                    cut="line",
                    outcome=outcome,
                    aggregate=aggregate,
                )
                self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
                errors = self.errors(result)
                self.assertEqual(len(errors), 1, result.stdout + result.stderr)
                self.assertIn("incomplete copy", errors[0])
                self.assertEqual(len(set(DIGEST.findall(errors[0]))), 2, errors[0])
                self.assertNotIn("::warning::", result.stdout)
                self.assertNotIn("missing:", result.stdout)

    def test_a_run_list_cut_inside_a_line_fails_the_step(self):
        # #98, AC11: the test above cuts the list at the end of a line. Cut inside its
        # last line, the list has every line, the last one a shorter name: compared as it
        # is, it would call the last run missing and no run unexpected, and after a failed
        # shard pass with a warning that names a run id that is none. The digests differ:
        # the step fails on them, and no run is called missing or made.
        first, second, third = sorted(self.RUNS)
        script = self.copy_step()["run"]
        for runs, outcome, aggregate in (
            (self.RUNS, "success", True),
            ({first: True, second: False}, "failure", False),
        ):
            with self.subTest(outcome=outcome):
                result, _, _ = copy_out(
                    script,
                    runs,
                    listed=[first, second, third],
                    cut="inside",
                    outcome=outcome,
                    aggregate=aggregate,
                )
                self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
                errors = self.errors(result)
                self.assertEqual(len(errors), 1, result.stdout + result.stderr)
                self.assertIn("incomplete copy", errors[0])
                self.assertEqual(len(set(DIGEST.findall(errors[0]))), 2, errors[0])
                self.assertNotIn("::warning::", result.stdout)
                self.assertNotIn("missing:", result.stdout)

    def test_runs_other_than_the_shards_fail_the_step_naming_them(self):
        # AC2: after a shard that passed, the run directories that hold a verdict.json are
        # exactly the runs the shard was to make. A listed run without one is missing, also
        # when its directory is there; a run that is not listed is unexpected.
        first, second, third = sorted(self.RUNS)
        script = self.copy_step()["run"]
        result, copied, _ = copy_out(script, {**self.RUNS, second: False})
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        errors = self.errors(result)
        self.assertEqual(len(errors), 1, result.stdout + result.stderr)
        self.assertRegex(errors[0], rf"missing: {second}\b")
        self.assertNotIn(first, errors[0])
        self.assertNotIn(third, errors[0])
        # The copy itself was whole: what the shard left is there to read and to upload.
        self.assertEqual(copied, {**self.COPIED, second: ["config.json"]})
        result, _, _ = copy_out(script, self.RUNS, listed=[first, third])
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        errors = self.errors(result)
        self.assertEqual(len(errors), 1, result.stdout + result.stderr)
        self.assertRegex(errors[0], rf"unexpected: {second}\b")
        absent = f"{PREFIX}-w1-async-none-T3-s000"
        result, _, _ = copy_out(script, self.RUNS, listed=[first, third, absent])
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        errors = self.errors(result)
        self.assertEqual(len(errors), 1, result.stdout + result.stderr)
        self.assertRegex(errors[0], rf"missing: {absent}\b")
        self.assertRegex(errors[0], rf"unexpected: {second}\b")

    def test_a_missing_aggregate_fails_the_step_after_a_shard_that_passed(self):
        # AC2: the shard's aggregate, `<prefix>-cells-<i>of<n>.csv`, is part of the result.
        result, copied, _ = copy_out(self.copy_step()["run"], self.RUNS, aggregate=False)
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        errors = self.errors(result)
        self.assertEqual(len(errors), 1, result.stdout + result.stderr)
        self.assertIn(f"{PREFIX}-cells-1of1.csv", errors[0])
        self.assertEqual(copied, {run: files for run, files in self.COPIED.items() if files})

    def test_a_complete_copy_of_a_failed_shard_passes_and_says_what_the_shard_left_out(self):
        # AC2: a shard that stopped midway left a run without a verdict.json and no
        # aggregate. The copy is whole, so the step passes, the incomplete run is copied for
        # the upload, and a warning names what the shard did not make: the step's status is
        # that of the copy, and the run step's own failure keeps the job red. An unexpected
        # run is no trace of a shard that stopped: it fails the step after any shard.
        first, second, third = sorted(self.RUNS)
        script = self.copy_step()["run"]
        left = {first: True, second: False}
        result, copied, _ = copy_out(
            script, left, listed=[first, second, third], outcome="failure", aggregate=False
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(copied, {first: ["config.json", "verdict.json"], second: ["config.json"]})
        self.assertEqual(self.errors(result), [])
        warnings = [line for line in result.stdout.splitlines() if line.startswith("::warning::")]
        self.assertEqual(len(warnings), 1, result.stdout + result.stderr)
        self.assertIn("complete copy of a failed shard", warnings[0])
        self.assertRegex(warnings[0], rf"missing: {second} {third}\b")
        self.assertIn(f"{PREFIX}-cells-1of1.csv", warnings[0])
        result, _, _ = copy_out(script, self.RUNS, listed=[first, third], outcome="failure")
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertRegex("\n".join(self.errors(result)), rf"unexpected: {second}\b")
        # A shard that made all its runs and ended with 1, a run off its expectation: whole.
        result, copied, _ = copy_out(script, self.RUNS, outcome="failure")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(copied, self.COPIED)
        self.assertNotIn("::warning::", result.stdout)

    def test_a_run_with_an_empty_verdict_is_a_run_the_shard_did_not_finish(self):
        # #98, AC11 (from the review of PR #128): a harness killed between creating
        # verdict.json and writing it leaves an empty file. Counted by presence, that run
        # was a made run and the copy of a shard that passed was complete. An empty verdict
        # is no result: the run is missing, as one without the file, after a shard that
        # passed (the step fails) and after one that failed (the warning names it). The
        # file is copied as it is, for the upload.
        first, second, third = sorted(self.RUNS)
        script = self.copy_step()["run"]
        copied_whole = {**self.COPIED, second: ["config.json", "verdict.json"]}
        result, copied, _ = copy_out(script, {**self.RUNS, second: ""})
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        errors = self.errors(result)
        self.assertEqual(len(errors), 1, result.stdout + result.stderr)
        self.assertIn("2 of 3 runs", errors[0])
        self.assertIn("verdict.json that is not empty", errors[0])
        self.assertRegex(errors[0], rf"missing: {second}\b")
        self.assertNotIn(first, errors[0])
        self.assertNotIn(third, errors[0])
        self.assertEqual(copied, copied_whole)
        result, copied, _ = copy_out(script, {**self.RUNS, second: ""}, outcome="failure")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.errors(result), [])
        warnings = [line for line in result.stdout.splitlines() if line.startswith("::warning::")]
        self.assertEqual(len(warnings), 1, result.stdout + result.stderr)
        self.assertIn("2 of 3 runs", warnings[0])
        self.assertRegex(warnings[0], rf"missing: {second}\b")
        self.assertEqual(copied, copied_whole)
        # An empty verdict of a run the shard was not to make is no made run either: it is
        # not called unexpected, and the listed runs are all there.
        other = f"{PREFIX}-w1-async-none-T3-s000"
        result, _, _ = copy_out(script, {**self.RUNS, other: ""}, listed=[first, second, third])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("complete copy: 3 of 3 runs", result.stdout)

    def warnings(self, result):
        return [line for line in result.stdout.splitlines() if line.startswith("::warning::")]

    def test_a_short_copy_is_read_again_and_used_once_it_is_whole(self):
        # #154, AC1, AC3, AC4: in eoa CI run 51725093959 the archive left the container
        # whole and no byte of the run list arrived, while the file in the container was
        # intact. A copy whose digest is not the container's is read again, each read
        # printed with both digests and the bytes that arrived, and is used once the
        # digests are equal. The output says a file was read again, and a `::warning::`
        # and a line of the job's summary each name the file and the reads.
        script = self.copy_step()["run"]
        reads = copy_reads(script)
        for cut, whole_from, again in (
            # No byte of either file at its first read.
            ("nothing", 2, {"runs.tar": 2, "runs.txt": 2}),
            # A short archive that tar would extract without an error is never extracted.
            ("member", 2, {"runs.tar": 2, "runs.txt": 1}),
            # The archive whole and the list short, as in that run, whole at the last read.
            ("line", reads, {"runs.tar": 1, "runs.txt": reads}),
        ):
            with self.subTest(cut=cut, whole_from=whole_from):
                result, copied, calls = copy_out(script, self.RUNS, cut=cut, whole_from=whole_from)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(copied, self.COPIED)
                self.assertEqual(self.errors(result), [])
                self.assertIn("complete copy: 3 of 3 runs", result.stdout)
                warnings = self.warnings(result)
                summary = [call[len("summary: ") :] for call in calls if call[:9] == "summary: "]
                late = [name for name, count in again.items() if count > 1]
                self.assertEqual(len(warnings), len(late), result.stdout)
                self.assertEqual(len(summary), len(late), summary)
                for (name, count), on_runner in zip(
                    again.items(), ("runs.tar", "listed.txt"), strict=True
                ):
                    self.assertEqual(reads_of(calls, name), count, calls)
                    printed = re.findall(
                        rf"(?m)^{re.escape(on_runner)} on the runner, read ([0-9]+) of {reads}: "
                        r"sha256 ([0-9a-f]{64}), ([0-9]+) bytes$",
                        result.stdout,
                    )
                    self.assertEqual(
                        [read for read, _, _ in printed],
                        [str(read) for read in range(1, count + 1)],
                        result.stdout,
                    )
                    inside = re.findall(
                        rf"(?m)^\S+/{re.escape(name)} in the container: sha256 ([0-9a-f]{{64}})$",
                        result.stdout,
                    )
                    # Each read is printed with both digests: only the last one's are equal.
                    self.assertEqual(len(inside), count, result.stdout)
                    self.assertEqual(len(set(inside)), 1, result.stdout)
                    equal = [digest == inside[0] for _, digest, _ in printed]
                    self.assertEqual(equal, [False] * (count - 1) + [True], result.stdout)
                    if cut == "nothing":
                        self.assertEqual(printed[0][2], "0", result.stdout)
                    said = rf"short copy of \S+/{re.escape(name)} at read [0-9]+ of {reads}: "
                    self.assertEqual(
                        len(re.findall(said + "it is read again", result.stdout)), count - 1
                    )
                    for lines in (warnings, summary):
                        named = [line for line in lines if f"/{name}" in line]
                        self.assertEqual(len(named), int(count > 1), lines)
                        for line in named:
                            self.assertIn(f"whole at read {count} of {reads}", line)
                            self.assertIn("short copy", line)

    def test_a_copy_that_is_short_at_every_read_fails_after_the_stated_reads(self):
        # #154, AC1, AC3: the reads are bounded by a stated number. When none gives the
        # file of the container, the step fails with the error it gave before it read a
        # file again, extracts nothing, and writes no warning: nothing was recovered.
        script = self.copy_step()["run"]
        reads = copy_reads(script)
        for outcome in ("success", "failure"):
            with self.subTest(outcome=outcome):
                result, copied, calls = copy_out(script, self.RUNS, cut="nothing", outcome=outcome)
                self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
                errors = self.errors(result)
                self.assertEqual(len(errors), 1, result.stdout + result.stderr)
                self.assertRegex(
                    errors[0],
                    r"^::error::incomplete copy: \S+/runs\.tar is sha256 [0-9a-f]{64} in the "
                    r"container and sha256 [0-9a-f]{64} on the runner, where 0 bytes arrived: "
                    r"it is not used$",
                )
                self.assertEqual(reads_of(calls, "runs.tar"), reads, calls)
                self.assertEqual(reads_of(calls, "runs.txt"), 0, calls)
                self.assertEqual(
                    re.findall(r"(?m)^runs\.tar on the runner, read ([0-9]+) of", result.stdout),
                    [str(read) for read in range(1, reads + 1)],
                )
                self.assertEqual(result.stdout.count("it is read again"), reads - 1)
                self.assertEqual(self.warnings(result), [])
                self.assertFalse([call for call in calls if call.startswith("summary: ")], calls)
                self.assertEqual(copied, {})

    def test_a_whole_copy_is_read_once_and_says_nothing_of_another_read(self):
        # #154, AC3: a copy that is right at once is one read of each file, with no line
        # about a second read, no warning and nothing in the job's summary.
        script = self.copy_step()["run"]
        result, copied, calls = copy_out(script, self.RUNS)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(copied, self.COPIED)
        self.assertEqual((reads_of(calls, "runs.tar"), reads_of(calls, "runs.txt")), (1, 1))
        self.assertEqual(
            re.findall(r"(?m) on the runner, read ([0-9]+) of ([0-9]+): ", result.stdout),
            [("1", str(copy_reads(script)))] * 2,
        )
        self.assertNotIn("read again", result.stdout)
        self.assertNotIn("short copy", result.stdout)
        self.assertEqual(self.warnings(result), [])
        self.assertFalse([call for call in calls if call.startswith("summary: ")], calls)

    def test_a_digest_the_container_does_not_give_is_asked_for_once(self):
        # #154, AC2: another read cannot repair a digest that was not read in the
        # container. The step fails at once, as it did: `sha256sum` runs once, no byte
        # is copied, also when a later read of the file would be whole.
        script = self.copy_step()["run"]
        for cut in ("digest", "empty"):
            with self.subTest(cut=cut):
                result, copied, calls = copy_out(script, self.RUNS, cut=cut, whole_from=2)
                self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
                errors = self.errors(result)
                self.assertEqual(len(errors), 1, result.stdout + result.stderr)
                self.assertRegex(
                    errors[0],
                    r"^::error::incomplete copy: sha256sum in the container printed no "
                    r"SHA-256 of \S+/runs\.tar: no byte of it is copied$",
                )
                self.assertEqual(len([call for call in calls if " -- sha256sum " in call]), 1)
                self.assertFalse([call for call in calls if " -- cat " in call], calls)
                self.assertNotIn("read again", result.stdout)
                self.assertEqual(copied, {})

    def test_the_step_reads_again_within_a_stated_bound_and_hides_no_failed_copy(self):
        # Ticket 3b.1, AC4, as #154 changes it: one loop reads a file again, bounded by the
        # constant COPY_READS, a small number; no other loop tries anything twice. No
        # swallowed status, no bind mount; the step runs whatever the outcome of the step
        # that ran the shard, which reaches it through `env:`.
        step = self.copy_step()
        self.assertIn("set -euo pipefail", step["run"])
        self.assertIn(copy_reads(step["run"]), (2, 3, 4, 5))
        loops = r"(?m)^ *((?:for|while|until)\b[^\n]*\b(?:retry|attempt|tries)\b.*)$"
        self.assertEqual(
            re.findall(loops, step["run"]),
            ["for (( attempt = 1; attempt <= COPY_READS; attempt++ )); do"],
        )
        self.assertNotRegex(
            step["run"],
            r"\b(while|until)\b[^\n]*;\s*do\b|\bretry\b|\|\|\s*(true|:)\b|set \+e",
        )
        self.assertNotRegex(step["run"], r"buildah[^\n]*(--volume\b|--mount\b|\s-v\s)")
        self.assertNotIn("continue-on-error", step)
        self.assertNotIn("${{", step["run"])
        self.assertIn("always()", step["if"])
        self.assertRegex(step["env"]["RUN_OUTCOME"], r"^\$\{\{ steps\.\w+\.outcome \}\}$")


class EoaCopyOut(CopyOutOfTheContainer, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))

    def test_the_smoke_step_names_the_shard_for_the_copy(self):
        # The copy step asks the harness for the runs of the shard the smoke step ran: the
        # matrix `smoke`, whole, under the prefix the smoke step gave the harness and wrote
        # to the job's environment before the run, so it is there after a failed run too.
        step = self.copy_step()
        self.assertEqual(step["env"]["RUN_OUTCOME"], "${{ steps.smoke.outcome }}")
        self.assertEqual(
            (step["env"]["MATRIX"], str(step["env"]["SHARD"]), str(step["env"]["SHARDS"])),
            ("smoke", "1", "1"),
        )
        smoke = next(
            other
            for job in self.workflow["jobs"].values()
            for other in job["steps"]
            if other.get("id") == "smoke"
        )["run"]
        named = smoke.index('echo "EOA_RUN_PREFIX=${EOA_RUN_PREFIX}" >> "${GITHUB_ENV}"')
        self.assertRegex(smoke[:named], r'EOA_RUN_PREFIX="\$\(date -u \+%Y%m%dT%H%M%SZ\)"')
        self.assertLess(named, smoke.index("sudo buildah run"))
        self.assertIn('EOA_RUN_PREFIX="${EOA_RUN_PREFIX}" /app/docker/entrypoint.sh', smoke)


class MatrixCopyOut(CopyOutOfTheContainer, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.workflow = yaml.safe_load(MATRIX_WORKFLOW.read_text(encoding="utf-8"))

    def test_the_shard_job_names_the_shard_for_the_copy(self):
        # The matrix, the shard and the execution's prefix are the job's own environment,
        # the one the step that ran the shard read; the step's env names nothing else.
        step = self.copy_step()
        self.assertEqual(step["env"]["RUN_OUTCOME"], "${{ steps.run.outcome }}")
        self.assertEqual(set(step["env"]), {"RUNS_DIR", "DEST", "RUN_OUTCOME"})
        shard = self.workflow["jobs"]["shard"]
        self.assertIn(step, shard["steps"])
        for name in ("SHARD", "SHARDS", "EOA_RUN_PREFIX"):
            with self.subTest(variable=name):
                self.assertIn(name, shard["env"])
        self.assertIn("MATRIX", self.workflow["env"])

    def test_both_workflows_run_one_copy_script(self):
        # One script, told apart by `env:` alone: what these tests show of one holds for both.
        eoa = [
            step
            for job in yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"].values()
            for step in job["steps"]
            if re.fullmatch(r"Copy the .* out of the container", step.get("name", ""))
        ]
        self.assertEqual([step["run"] for step in eoa], [self.copy_step()["run"]])

    def test_every_file_leaves_a_container_through_one_checked_copy(self):
        # One function, the same text wherever a step takes a file out of a working
        # container, in the three workflows (bench.yml since ticket 4c.1, #16): what the tests
        # show of it in one step holds in all.
        # Only that function writes what `cat` prints in a container to a file.
        texts, names = set(), []
        for workflow in (WORKFLOW, MATRIX_WORKFLOW, BENCH_WORKFLOW):
            jobs = yaml.safe_load(workflow.read_text(encoding="utf-8"))["jobs"]
            for step in (step for job in jobs.values() for step in job["steps"]):
                run = step.get("run", "")
                function = checked_out(run)
                rest = run.replace(function or "", "")
                with self.subTest(step=step.get("name")):
                    self.assertNotRegex(rest, r"\bcat [^\n|>]*[^\n|>]>\s")
                if function is not None:
                    texts.add(function)
                    names.append(step["name"])
                    with self.subTest(step=step["name"]):
                        self.assertRegex(rest, r"(?m)^checked_out \S+ \S+$")
        self.assertEqual(len(texts), 1, texts)
        self.assertEqual(
            names,
            [
                "Copy the smoke runs and their aggregate out of the container",
                "Copy the runs and the shard's aggregate out of the container",
                "Check that the run directories are the runs of the matrix",
                "Aggregate the runs of all shards",
                "Copy the benchmark out of the container",
            ],
        )
        function = texts.pop()
        # #154, AC5: the testing guide states the function's number of reads as it is.
        guide = (ROOT / "docs" / "testing.md").read_text(encoding="utf-8")
        reads = copy_reads(function)
        self.assertIn(f"at most {reads} reads in all (the constant `COPY_READS`", guide)
        self.assertIn(f"whole at read 2 of {reads}", guide)
        self.assertIn("`GITHUB_STEP_SUMMARY`", guide)
        self.assertEqual(function.count(' > "$2"'), 1, function)
        self.assertIn('in_container cat "$1" > "$2"', function)


def bench_dispatched(runner_class="arm64", ref="refs/heads/feat/sprint-4c-measure"):
    """The contexts of a dispatch of bench.yml on a branch whose tip is `HEAD`."""
    github = {
        "event_name": "workflow_dispatch",
        "ref": ref,
        "sha": HEAD,
        "event": {"label": None, "pull_request": None},
    }
    return github, {"class_": runner_class}


def bench_labeled(label="bench"):
    """The contexts of a run of bench.yml that adding `label` to pull request 93 starts: its
    head is `HEAD`, and GITHUB_SHA names the merge commit, `MERGE`. A label run has no input."""
    github, _ = labeled(label)
    return github, {"class_": None}


BENCH_CLASSES = {"arm64": "CI_RUNS_ON", "amd64": "AMD64_RUNS_ON"}


# What a benchmark leaves under its prefix (eoa.harness.bench.FILES).
BENCH_FILES = {
    "versions.json": '{"arch": "aarch64"}\n',
    "times.csv": "fix,arch,repetition,call,ms\nnone,aarch64,0,0,1.500000\n",
    "method.json": '{"percentile": "nearest-rank"}\n',
    "bench.csv": "fix,arch,count,p50_ms,p99_ms\n"
    "none,aarch64,1000,1.500000,2.500000\n"
    "client,aarch64,1000,1.600000,2.600000\n"
    "server,aarch64,1000,1.700000,2.700000\n"
    "both,aarch64,1000,1.800000,2.800000\n",
}


def bench_copy(script, files, *, cut="whole", whole_from=None):
    """Run bench.yml's copy step against the stand-in for `sudo buildah run`.

    `files` is what the benchmark left under its prefix in the container. Gives the step's
    result, what it left in the destination ({path under it: text}), the commands it ran
    through `sudo` and the lines it wrote to the job's summary."""
    reader = {} if whole_from is None else {"STAND_IN_WHOLE_FROM": str(whole_from)}
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        source = root / "container" / "experiments" / "bench"
        (source / PREFIX).mkdir(parents=True)
        for name, text in files.items():
            (source / PREFIX / name).write_text(text, encoding="utf-8")
        # Another execution's directory in the same root: it is no part of this copy.
        (source / "other").mkdir()
        (source / "other" / "bench.csv").write_text("other\n", encoding="utf-8")
        destination = root / "runner" / "upload"
        result, calls, _ = run_step(
            script,
            root,
            cut=cut,
            BENCH_DIR=str(source),
            DEST=str(destination),
            EOA_RUN_PREFIX=PREFIX,
            ARCH="arm64",
            COMMIT=HEAD,
            **reader,
        )
        copied = {
            str(path.relative_to(destination)): path.read_text(encoding="utf-8")
            for path in sorted(destination.rglob("*"))
            if path.is_file()
        }
        written = root / "summary"
        summary = written.read_text(encoding="utf-8").splitlines() if written.exists() else []
    return result, copied, calls, summary


class BenchWorkflow(unittest.TestCase):
    """Checks of .github/workflows/bench.yml: ticket 4c.1, AC7 (#16).

    The label `bench` on a pull request builds the image at that PR's head as matrix.yml
    does, on both runner classes, runs `allinone bench` with the benchmark's own counts, and
    uploads the benchmark's directory as an artifact named with the commit and the
    architecture; a dispatch does the same on the one class it is given. No job runs Compose.
    """

    @classmethod
    def setUpClass(cls):
        cls.text = BENCH_WORKFLOW.read_text(encoding="utf-8")
        cls.workflow = yaml.safe_load(cls.text)
        cls.jobs = cls.workflow["jobs"]
        cls.matrix = yaml.safe_load(MATRIX_WORKFLOW.read_text(encoding="utf-8"))

    def step(self, pattern):
        steps = [
            step
            for step in self.jobs["bench"]["steps"]
            if re.search(pattern, step.get("name", "")) or re.search(pattern, step.get("uses", ""))
        ]
        self.assertEqual(len(steps), 1, pattern)
        return steps[0]

    def classes(self, event):
        """The classes the one job runs on for `event`: the entries of its job matrix, whose
        list is one `fromJSON` of an expression that gives a JSON text."""
        matrix = self.jobs["bench"]["strategy"]["matrix"]
        self.assertEqual(list(matrix), ["arch"])
        found = re.fullmatch(r"\$\{\{ fromJSON\((.+)\) \}\}", matrix["arch"])
        self.assertIsNotNone(found, matrix["arch"])
        return json.loads(_evaluate(found.group(1), event[0], inputs=event[1]))

    def render(self, template, event, arch=None):
        """`template` as the job of the class `arch` reads it in a run of `event`: the
        workflow's `env`, then the job's, which holds the class."""
        github, inputs = event
        contexts = {"inputs": inputs, "matrix": {"arch": arch}, "runner": {"temp": "/tmp/runner"}}
        env = {}
        for block in (self.workflow["env"], self.jobs["bench"].get("env", {})):
            for name, value in block.items():
                env[name] = render(str(value), github, env=dict(env), **contexts)
        return render(template, github, env=env, **contexts)

    def test_starts_on_a_label_and_on_a_dispatch_with_the_class_as_its_one_input(self):
        # PyYAML reads the key `on` as True. The two ways in are matrix.yml's: a dispatch
        # needs the file on the default branch, which bench.yml reaches with the release, so
        # the benchmark of a sprint runs from a label on its pull request.
        triggers = self.workflow[True]
        self.assertEqual(set(triggers), {"pull_request", "workflow_dispatch"})
        self.assertEqual(triggers["pull_request"], {"types": ["labeled"]})
        self.assertEqual(triggers["pull_request"], self.matrix[True]["pull_request"])
        inputs = triggers["workflow_dispatch"]["inputs"]
        self.assertEqual(set(inputs), {"class"})
        self.assertEqual(inputs["class"]["type"], "choice")
        self.assertEqual(inputs["class"]["options"], ["arm64", "amd64"])
        self.assertEqual(inputs["class"]["default"], "arm64")
        # The class input is matrix.yml's, option for option.
        matrix_class = self.matrix[True]["workflow_dispatch"]["inputs"]["class"]
        self.assertEqual(inputs["class"], matrix_class)

    def test_only_the_label_bench_starts_the_job(self):
        # One job, with no `needs`: its condition alone decides whether a runner is used. It
        # is matrix.yml's `build` condition with this workflow's label.
        self.assertEqual(list(self.jobs), ["bench"])
        self.assertNotIn("needs", self.jobs["bench"])
        condition = self.jobs["bench"]["if"]
        self.assertEqual(
            condition, self.matrix["jobs"]["build"]["if"].replace("'matrix'", "'bench'")
        )
        for event, runs in (
            (bench_labeled("bench"), True),
            (bench_labeled("bug"), False),
            (bench_labeled("matrix"), False),
            (bench_labeled("bench-later"), False),
            (bench_labeled("Bench "), False),
            (bench_dispatched("arm64"), True),
            (bench_dispatched("amd64"), True),
        ):
            with self.subTest(label=str(event[0]["event"]["label"]), inputs=event[1]):
                self.assertEqual(bool(_evaluate(condition, event[0], inputs=event[1])), runs)
        # The condition reads no matrix value: GitHub evaluates such a condition before it
        # expands the job matrix, so another label starts one skipped job and no runner.
        self.assertNotIn("matrix.", condition)
        self.assertNotRegex(condition, r"always\(\)|cancelled\(\)|failure\(\)")

    def test_a_label_run_is_both_classes_and_a_dispatch_the_one_it_names(self):
        # AC7: the label runs both classes; a dispatch runs its class, `arm64` when it
        # names none. The list is never built from the input's text: each of its three
        # values is a literal of the workflow.
        self.assertEqual(self.classes(bench_labeled()), ["arm64", "amd64"])
        self.assertEqual(self.classes(bench_dispatched("arm64")), ["arm64"])
        self.assertEqual(self.classes(bench_dispatched("amd64")), ["amd64"])
        self.assertEqual(self.classes(bench_dispatched(None)), ["arm64"])
        self.assertEqual(self.classes(bench_dispatched("other")), ["arm64"])
        self.assertNotIn("format(", self.jobs["bench"]["strategy"]["matrix"]["arch"])
        # One class that fails does not cancel the other: each is a result of its own.
        self.assertIs(self.jobs["bench"]["strategy"]["fail-fast"], False)

    def test_each_class_reads_its_runner_from_its_variable(self):
        # `arm64` is CI_RUNS_ON, the GB10; `amd64` is AMD64_RUNS_ON. The expression is the
        # one of matrix.yml's jobs with the job matrix's class where a dispatch's input is,
        # with no fallback to a GitHub-hosted runner.
        runs_on = self.jobs["bench"]["runs-on"]
        self.assertEqual(
            runs_on, self.matrix["jobs"]["build"]["runs-on"].replace("inputs.class", "matrix.arch")
        )
        found = re.match(r"^\$\{\{ fromJSON\(vars\[(.+)\]\) \}\}$", runs_on)
        self.assertIsNotNone(found, runs_on)
        for event in (bench_labeled(), bench_dispatched("arm64"), bench_dispatched("amd64")):
            for runner_class in self.classes(event):
                with self.subTest(event=event[0]["event_name"], runner_class=runner_class):
                    self.assertEqual(
                        _evaluate(found.group(1), event[0], matrix={"arch": runner_class}),
                        BENCH_CLASSES[runner_class],
                    )
        variables = {
            _evaluate(found.group(1), bench_labeled()[0], matrix={"arch": runner_class})
            for runner_class in self.classes(bench_labeled())
        }
        self.assertEqual(variables, {"CI_RUNS_ON", "AMD64_RUNS_ON"})
        self.assertNotRegex(self.text, r"(ubuntu|macos|windows)-latest")
        self.assertEqual(
            set(re.findall(r"\b[A-Z0-9]+_RUNS_ON\b", self.text)), {"CI_RUNS_ON", "AMD64_RUNS_ON"}
        )

    def test_a_skipped_job_never_takes_the_check_name_of_a_job_that_ran(self):
        # As in matrix.yml: every label added to a pull request starts a run, and a PR's
        # checks keep the latest check of each name. GitHub shows a skipped job's name as
        # written, so the name is an expression that gives a class's name only where the
        # job's own condition holds.
        template = self.jobs["bench"]["name"]
        ran = set()
        for event in (bench_labeled(), bench_dispatched("arm64"), bench_dispatched("amd64")):
            for runner_class in self.classes(event):
                with self.subTest(event=event[0]["event_name"], runner_class=runner_class):
                    self.assertEqual(self.render(template, event, runner_class), runner_class)
                ran.add(self.render(template, event, runner_class))
        self.assertEqual(ran, {"arm64", "amd64"})
        ran |= {"bench", "bench (arm64)", "bench (amd64)"}
        for label in ("bug", "matrix", "bench-later"):
            with self.subTest(label=label):
                shown = self.render(template, bench_labeled(label))
                self.assertEqual(shown, "no bench label")
                self.assertNotIn(shown, ran)
        self.assertNotIn(template, ran)
        # The expression is matrix.yml's form, and what a pull request lists for a skipped
        # job: it is kept as short.
        theirs = self.matrix["jobs"]["build"]["name"]
        self.assertEqual(
            template, theirs.replace("matrix", "bench").replace("'build'", "matrix.arch")
        )
        self.assertLessEqual(len(template), 110, template)
        self.assertNotIn("event_name", template)

    def test_the_commit_is_the_head_of_the_pull_request_on_a_label_run(self):
        # AC7: the image built, the commit versions.json records and the artifact's name are
        # the PR's head, not the merge commit GITHUB_SHA names on a pull request; on a
        # dispatch, the tip of the branch. Both expressions are matrix.yml's.
        for name in ("COMMIT", "IMAGE"):
            with self.subTest(name=name):
                self.assertEqual(self.workflow["env"][name], self.matrix["env"][name])
        for event in (bench_labeled(), bench_dispatched("amd64")):
            with self.subTest(event=event[0]["event_name"]):
                self.assertEqual(self.render("${{ env.COMMIT }}", event, "amd64"), HEAD)
                self.assertEqual(
                    self.render("${{ env.IMAGE }}", event, "amd64"), f"localhost/eoa-app:{HEAD}"
                )
        self.assertNotIn(MERGE, self.render("${{ env.COMMIT }} ${{ env.IMAGE }}", bench_labeled()))
        checkout = self.step(r"^actions/checkout@")
        self.assertEqual(checkout["with"]["ref"], "${{ env.COMMIT }}")
        self.assertIs(checkout["with"]["persist-credentials"], False)
        # The benchmark is given that commit, and no step reads GITHUB_SHA.
        self.assertIn('EOA_GIT_SHA="${COMMIT}"', self.step("^Run the benchmark")["run"])
        self.assertNotIn("GITHUB_SHA", scripts(self.jobs["bench"]))

    def test_the_inputs_are_checked_before_they_are_used(self):
        # The class is the job matrix's, in the job's `env`, and each class's job checks that
        # its runner's architecture is the class's, as matrix.yml's `build` does.
        steps = self.jobs["bench"]["steps"]
        self.assertEqual(steps[0]["name"], "Check the inputs")
        check = steps[0]["run"]
        self.assertIn('[[ ! "${COMMIT}" =~ ^[0-9a-f]{40}$ ]]', check)
        self.assertIn('case "${ARCH}-${RUNNER_ARCH}" in', check)
        self.assertIn("arm64-ARM64|amd64-X64) ;;", check)
        theirs = self.matrix["jobs"]["build"]["steps"][0]["run"]
        for line in check.splitlines():
            with self.subTest(line=line):
                self.assertIn(line, theirs.splitlines())
        self.assertEqual(self.jobs["bench"]["env"], {"ARCH": "${{ matrix.arch }}"})
        self.assertNotIn("ARCH", self.workflow["env"])
        for event in (bench_labeled(), bench_dispatched("amd64")):
            for runner_class in self.classes(event):
                with self.subTest(event=event[0]["event_name"], runner_class=runner_class):
                    self.assertEqual(
                        self.render("${{ env.ARCH }}", event, runner_class), runner_class
                    )

    def test_the_image_is_built_as_matrix_yml_builds_it(self):
        # The checkout, the install of buildah and the build are the steps of matrix.yml's
        # `build` job, text for text; the image id is read by the same commands.
        theirs = {step["name"]: step for step in self.matrix["jobs"]["build"]["steps"]}
        for name in ("Check out the commit", "Install buildah", "Build eoa-app"):
            with self.subTest(step=name):
                self.assertEqual(self.step(f"^{name}$"), theirs[name])
        read = self.step("^Read the image id$")["run"]
        inspect = (
            "sudo buildah inspect --storage-driver vfs --type image "
            "--format '{{.FromImageID}}' \"${IMAGE}\""
        )
        for line in (
            inspect,
            'if [[ "${printed}" =~ ^[0-9a-f]{64}$ ]]; then',
            'image_id="sha256:${printed}"',
            'if [[ ! "${image_id}" =~ ^sha256:[0-9a-f]{64}$ ]]; then',
        ):
            with self.subTest(line=line):
                self.assertIn(line, read)
                self.assertIn(line, theirs["Read the image id"]["run"])
        # The id goes to the steps after it, and the working container is made from the image.
        self.assertIn('echo "EOA_IMAGE_ID=${image_id}" >> "${GITHUB_ENV}"', read)
        self.assertIn('container="$(sudo buildah from --storage-driver vfs "${IMAGE}")"', read)

    def test_the_benchmark_runs_in_allinone_with_its_own_counts(self):
        # No count on the line: the 5 repetitions of 200 calls are the benchmark's defaults,
        # so a dispatch is always the whole benchmark.
        names = [step["name"] for step in self.jobs["bench"]["steps"]]
        run = self.step("^Run the benchmark in the all-in-one launcher with buildah run$")
        self.assertLess(names.index("Read the image id"), names.index(run["name"]))
        self.assertEqual(run["id"], "run")
        lines = [line for line in run["run"].splitlines() if "buildah run" in line]
        self.assertEqual(
            lines,
            [
                "sudo buildah run --isolation chroot --storage-driver vfs --user 10001:10001"
                ' "${container}" -- /usr/bin/env EOA_LAUNCHER=allinone-buildah-run'
                ' EOA_HARNESS_ROOT=/tmp/eoa-harness EOA_GIT_SHA="${COMMIT}"'
                ' EOA_IMAGE_ID="${EOA_IMAGE_ID}" EOA_RUN_PREFIX="${EOA_RUN_PREFIX}"'
                " /app/docker/entrypoint.sh allinone bench"
            ],
        )
        self.assertNotRegex(run["run"], r"--calls|--repetitions")
        # The prefix is written to the job's environment before the run, for the copy.
        named = run["run"].index('echo "EOA_RUN_PREFIX=${EOA_RUN_PREFIX}" >> "${GITHUB_ENV}"')
        self.assertRegex(run["run"][:named], r'EOA_RUN_PREFIX="\$\(date -u \+%Y%m%dT%H%M%SZ\)"')
        self.assertLess(named, run["run"].index("sudo buildah run"))

    def test_the_job_and_the_benchmark_have_bounded_timeouts_that_add_up(self):
        # The job's bound holds the build's, which is the bound matrix.yml gives the job that
        # builds the same image, then the benchmark step's, then 10 minutes for the rest.
        job = self.jobs["bench"]["timeout-minutes"]
        step = self.step("^Run the benchmark")["timeout-minutes"]
        build = self.matrix["jobs"]["build"]["timeout-minutes"]
        self.assertIsInstance(job, int)
        self.assertIsInstance(step, int)
        self.assertEqual(job, build + step + 10)
        self.assertTrue(10 <= step <= 30, step)
        comment = self.text.split("  bench:\n")[0].rsplit("jobs:\n", 1)[1]
        for part in (f"{job} minutes", f"#   {build}  the build", f"#   {step}  the benchmark"):
            with self.subTest(part=part):
                self.assertIn(part, comment)

    def test_the_benchmark_is_uploaded_named_with_the_commit_and_the_architecture(self):
        upload = self.step(r"^actions/upload-artifact@")
        self.assertEqual(upload["with"]["if-no-files-found"], "error")
        # A labelled run uploads one artifact per class, each named with the PR's head; a
        # dispatch uploads its class's.
        named = {
            self.render(upload["with"]["name"], bench_labeled(), runner_class)
            for runner_class in self.classes(bench_labeled())
        }
        self.assertEqual(named, {f"bench-{HEAD}-arm64", f"bench-{HEAD}-amd64"})
        for runner_class in ("arm64", "amd64"):
            with self.subTest(runner_class=runner_class):
                event = bench_dispatched(runner_class)
                self.assertEqual(
                    self.render(upload["with"]["name"], event, runner_class),
                    f"bench-{HEAD}-{runner_class}",
                )
        copy = self.step("^Copy the benchmark out of the container$")
        self.assertEqual(upload["with"]["path"], copy["env"]["DEST"])
        self.assertEqual(copy["env"]["BENCH_DIR"], "/tmp/eoa-harness/experiments/bench")
        # Neither runs after a benchmark that failed: nothing that is no result is published.
        for step in (copy, upload):
            self.assertNotIn("if", step)
        names = [step["name"] for step in self.jobs["bench"]["steps"]]
        self.assertEqual(
            names[-3:],
            [
                "Run the benchmark in the all-in-one launcher with buildah run",
                "Copy the benchmark out of the container",
                "Upload the benchmark",
            ],
        )

    def test_a_whole_copy_is_the_benchmarks_directory_under_its_prefix(self):
        script = self.step("^Copy the benchmark")["run"]
        result, copied, calls, summary = bench_copy(script, BENCH_FILES)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(copied, {f"{PREFIX}/{name}": text for name, text in BENCH_FILES.items()})
        self.assertEqual(reads_of(calls, "bench.tar"), 1)
        self.assertEqual(len([call for call in calls if " -- sha256sum " in call]), 1)
        # The summary of the job shows the rows.
        self.assertIn(f"### bench arm64 at {HEAD}", summary)
        for row in BENCH_FILES["bench.csv"].splitlines():
            self.assertIn(row, summary)
        self.assertNotIn("::warning::", result.stdout)

    def test_a_short_copy_is_read_again_and_one_short_at_every_read_fails_the_step(self):
        script = self.step("^Copy the benchmark")["run"]
        reads = copy_reads(script)
        result, copied, calls, summary = bench_copy(script, BENCH_FILES, cut="byte", whole_from=2)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(sorted(copied), sorted(f"{PREFIX}/{name}" for name in BENCH_FILES))
        self.assertEqual(reads_of(calls, "bench.tar"), 2)
        self.assertIn(f"whole at read 2 of {reads}", result.stdout)
        self.assertTrue(any("short copy" in line for line in summary), summary)
        result, copied, calls, _ = bench_copy(script, BENCH_FILES, cut="nothing")
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertRegex(result.stdout, r"::error::incomplete copy: \S+/bench\.tar is sha256 ")
        self.assertEqual(reads_of(calls, "bench.tar"), reads)
        self.assertEqual(copied, {})

    def test_a_copy_that_is_no_whole_benchmark_fails_the_step(self):
        # A benchmark that succeeded left its four files, bench.csv with a row per fix value:
        # a copy without one of them, or with a shorter bench.csv, is published nowhere.
        script = self.step("^Copy the benchmark")["run"]
        for name in BENCH_FILES:
            for label, left in (
                ("missing", {key: text for key, text in BENCH_FILES.items() if key != name}),
                ("empty", {**BENCH_FILES, name: ""}),
            ):
                with self.subTest(name=name, state=label):
                    result, _, _, summary = bench_copy(script, left)
                    self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
                    self.assertIn(
                        f"::error::the copy is not a benchmark: {name} is missing or empty",
                        result.stdout,
                    )
                    self.assertEqual(summary, [])
        short = "".join(BENCH_FILES["bench.csv"].splitlines(keepends=True)[:4])
        result, _, _, summary = bench_copy(script, {**BENCH_FILES, "bench.csv": short})
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("bench.csv has 4 lines, not its header and one row per", result.stdout)
        self.assertEqual(summary, [])

    def test_the_copy_step_names_the_benchmarks_files_as_the_benchmark_does(self):
        # The names are a constant of src/eoa/harness/bench.py, read as text: this suite runs
        # on a host without the package's dependencies.
        source = (ROOT / "src" / "eoa" / "harness" / "bench.py").read_text(encoding="utf-8")
        self.assertIn(
            '\nFILES = ("versions.json", "times.csv", "method.json", "bench.csv")\n', source
        )
        self.assertIn(
            "for name in versions.json times.csv method.json bench.csv; do",
            self.step("^Copy the benchmark")["run"],
        )

    def test_no_step_swallows_an_error_binds_a_mount_or_runs_compose(self):
        self.assertNotRegex(self.text, r"continue-on-error")
        script = scripts(self.jobs["bench"])
        self.assertNotRegex(script, r"\|\|\s*(true|:)\b|set \+e")
        self.assertNotRegex(
            script,
            r"buildah[^\n]*(--volume\b|--mount\b|\s-v\s)|--cap-add|--privileged|--security-opt",
        )
        self.assertNotRegex(script, r"\b(docker|podman)[ -]compose\b|\bmake \w")
        # The one engine is buildah: no step runs docker or podman.
        self.assertNotRegex(script, r"(?m)^\s*(sudo )?(docker|podman)\s")
        for step in self.jobs["bench"]["steps"]:
            if "run" in step:
                with self.subTest(step=step["name"]):
                    self.assertIn("set -euo pipefail", step["run"])

    def test_no_script_interpolates_an_expression(self):
        # The class and the commit are data: they reach a script through `env:`.
        self.assertNotIn("${{", scripts(self.jobs["bench"]))

    def test_third_party_actions_are_pinned_by_commit_as_in_matrix_yml(self):
        uses = [step["uses"] for step in self.jobs["bench"]["steps"] if "uses" in step]
        self.assertEqual(len(uses), len(re.findall(r"^\s+uses: ", self.text, re.MULTILINE)))
        pinned = {
            step["uses"]
            for job in self.matrix["jobs"].values()
            for step in job["steps"]
            if "uses" in step
        }
        for action in uses:
            with self.subTest(uses=action):
                self.assertRegex(action, r"^[\w.-]+/[\w.-]+@[0-9a-f]{40}$")
                self.assertIn(action, pinned)

    def test_permissions_are_read_only(self):
        self.assertEqual(self.workflow["permissions"], {"contents": "read"})
        self.assertNotIn("permissions", self.jobs["bench"])

    def test_a_group_holds_the_dispatches_of_one_branch_and_class(self):
        block = self.workflow["concurrency"]
        self.assertIs(block["cancel-in-progress"], False)
        groups = [
            render(block["group"], github, inputs=inputs)
            for github, inputs in (
                bench_dispatched("arm64"),
                bench_dispatched("amd64"),
                bench_dispatched("arm64", "refs/heads/dev"),
                bench_dispatched("amd64", "refs/heads/dev"),
            )
        ]
        self.assertEqual(len(set(groups)), len(groups), groups)
        again = bench_dispatched("arm64")
        self.assertEqual(groups[0], render(block["group"], again[0], inputs=again[1]))
        # No group of matrix.yml is one of these: a benchmark never waits for a matrix.
        self.assertTrue(all(group.startswith("bench-") for group in groups), groups)

    def test_two_labelled_runs_of_one_pull_request_queue_and_none_is_cancelled(self):
        # The labelled runs of one pull request hold one group, so a second waits for the
        # first, and a run that runs is never cancelled. The label is part of the group, as
        # in matrix.yml: a run that another label starts and skips neither waits for a
        # benchmark nor takes the place of one that waits. A dispatch names a branch and a
        # class, and is in neither.
        block = self.workflow["concurrency"]
        self.assertIs(block["cancel-in-progress"], False)

        def of(event):
            return render(block["group"], event[0], inputs=event[1])

        self.assertEqual(of(bench_labeled()), "bench-93-bench")
        self.assertEqual(len({of(bench_labeled()) for _ in range(3)}), 1)
        groups = [
            of(event)
            for event in (
                bench_labeled(),
                bench_labeled("bug"),
                bench_labeled("matrix"),
                bench_dispatched("arm64"),
                bench_dispatched("amd64"),
            )
        ]
        self.assertEqual(len(set(groups)), len(groups), groups)
        other = bench_labeled()
        other[0]["event"]["pull_request"]["number"] = 94
        self.assertEqual(of(other), "bench-94-bench")
        # The two classes of a labelled run are jobs of one run: the group is the run's, so
        # neither class waits for the other.
        self.assertNotIn("concurrency", self.jobs["bench"])
        self.assertNotIn("matrix.", block["group"])


if __name__ == "__main__":
    unittest.main()
