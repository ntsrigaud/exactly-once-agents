"""Checks of .github/workflows/eoa-ci.yml: ticket 1.1, AC5 and AC6 (ADR 0009), and ticket 2.4,
AC1 and AC5 (the native tier).

The project's own workflow (the template's ci.yml is template-owned and never edited) runs the
native tier on the three runner classes (the static checks, then ruff and mypy, then the unit
and property tests, in the locked environment of a pinned uv), builds eoa-app with buildah on
the two Linux classes,
and runs the all-in-one spike in the GB10 build job. Every job reads its runner from a
repository variable, with no fallback to a GitHub-hosted runner (ADR 0004).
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
