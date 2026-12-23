"""Checks of .github/workflows/eoa-ci.yml: ticket 1.1, AC5 and AC6 (ADR 0009), ticket 2.4,
AC1 and AC5 (the native tier), and ticket 2b.3, AC1 and AC2 (sprint-branch pushes; ADR 0011).

The project's own workflow (the template's ci.yml is template-owned and never edited) runs the
native tier on the three runner classes (the static checks, then ruff and mypy, then the unit
and property tests, in the locked environment of a pinned uv), builds eoa-app with buildah on
the two Linux classes,
and runs the all-in-one spike in the GB10 build job. It runs on pull requests and on pushes to
dev, main and the sprint branches, and no job runs Compose (ADR 0011). Every job reads its
runner from a repository variable, with no fallback to a GitHub-hosted runner (ADR 0004).
"""

import re
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github" / "workflows" / "eoa-ci.yml"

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


def _evaluate(expression, github):
    """Evaluate the expressions the concurrency block uses: property paths, `==`, `||`,
    `&&`, string literals and `format()`. Anything else fails the eval."""
    python = expression.replace("||", " or ").replace("&&", " and ")
    names = {"github": _context(github), "format": lambda f, *a: f.format(*map(str, a))}
    return eval(python, {"__builtins__": {}}, names)  # noqa: S307 - a pinned repo file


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


if __name__ == "__main__":
    unittest.main()
