""".github/workflows/release-image.yml, which builds and pushes the released image (#19, AC1).

The workflow is read as data, and its scripts run here with a stand-in `buildah` that notes each
call: nothing is built or pushed. What only a real run shows is that GitHub's registry takes the
images: the maintainer starts it, and the pull request lists what it must print.

Run: make docker-test
"""

from __future__ import annotations

import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github" / "workflows"
COMMIT = "0123456789abcdef0123456789abcdef01234567"
PACKAGE = "ghcr.io/ntsrigaud/eoa-app"
DIGEST = "sha256:" + "c" * 64
TOKEN = "not-a-real-token"

BUILDAH = r"""#!/bin/sh
echo "$*" >> "$STUB_CALLS"
case " $* " in
  *" login "*) read -r given; [ "$given" = "$REGISTRY_TOKEN" ] || exit 9 ;;
  *" manifest inspect "*) printf '%s\n' "$STUB_LIST" ;;
  *"docker-archive:"*) for last; do :; done; last=${last#docker-archive:}; echo i > "${last%%:*}" ;;
esac
while [ $# -gt 0 ]; do
  if [ "$1" = --digestfile ]; then printf '%s' "$STUB_DIGEST" > "$2"; fi
  shift
done
"""


class TheWorkflow(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.text = (WORKFLOWS / "release-image.yml").read_text(encoding="utf-8")
        cls.workflow = yaml.safe_load(cls.text)
        cls.jobs = cls.workflow["jobs"]

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.tmp = Path(temporary.name)
        self.calls = self.tmp / "calls"
        self.calls.touch()
        for name, text in (("buildah", BUILDAH), ("sudo", '#!/bin/sh\nexec "$@"\n')):
            (self.tmp / name).write_text(text, encoding="utf-8")
            (self.tmp / name).chmod(0o755)
        (self.tmp / "runner").mkdir()
        self.env = os.environ | {
            "PATH": f"{self.tmp}{os.pathsep}{os.environ['PATH']}",
            "STUB_CALLS": str(self.calls),
            "STUB_DIGEST": DIGEST,
            "STUB_LIST": '{"architecture": "arm64"} {"architecture": "amd64"}',
            "RUNNER_TEMP": str(self.tmp / "runner"),
            "RUNNER_ARCH": "ARM64",
            "GITHUB_STEP_SUMMARY": str(self.tmp / "summary"),
            "GITHUB_ACTOR": "someone",
            "GITHUB_REPOSITORY": "ntsrigaud/exactly-once-agents",
            "GITHUB_REF_TYPE": "tag",
            "GITHUB_REF_NAME": "v9.8.7",
            "REGISTRY_TOKEN": TOKEN,
            "COMMIT": COMMIT,
            "PACKAGE": PACKAGE,
            "IMAGE": f"localhost/eoa-app:{COMMIT}",
            "ARCH": "arm64",
        }

    def step(self, job: str, name: str) -> dict[str, Any]:
        (step,) = [each for each in self.jobs[job]["steps"] if each.get("name") == name]
        return step

    def run_step(self, job: str, name: str, **env: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["bash", "-c", self.step(job, name)["run"]],
            env=self.env | env,
            cwd=self.tmp,
            capture_output=True,
            text=True,
            check=False,
        )

    def passes(self, job: str, name: str, **env: str) -> str:
        done = self.run_step(job, name, **env)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertNotIn(TOKEN, done.stdout + done.stderr)
        return done.stdout

    def called(self) -> list[str]:
        return self.calls.read_text(encoding="utf-8").splitlines()

    def test_it_runs_on_a_version_s_tag_and_a_dispatch_and_never_on_a_pull_request(self) -> None:
        # PyYAML reads the key `on` as True.
        triggers = self.workflow[True]
        self.assertEqual(set(triggers), {"push", "workflow_dispatch"})
        self.assertEqual(triggers["push"], {"tags": ["v*"]})

    def test_the_two_classes_build_each_on_its_own_machine(self) -> None:
        build = self.jobs["build"]
        self.assertEqual(build["strategy"]["matrix"], {"arch": ["arm64", "amd64"]})
        self.assertEqual(
            build["runs-on"],
            "${{ fromJSON(vars[matrix.arch == 'amd64' && 'AMD64_RUNS_ON' || 'BUILD_RUNS_ON']) }}",
        )
        self.assertEqual(self.jobs["release"]["runs-on"], "${{ fromJSON(vars.BUILD_RUNS_ON) }}")
        self.assertEqual(self.jobs["release"]["needs"], "build")
        self.assertNotRegex(self.text, r"(ubuntu|macos|windows)-latest")

    def test_only_its_jobs_may_write_packages_and_the_one_secret_is_the_job_s_token(self) -> None:
        self.assertEqual(self.workflow["permissions"], {"contents": "read"})
        for name, job in self.jobs.items():
            with self.subTest(name):
                wanted = {"contents": "read", "packages": "write"}
                self.assertEqual(job["permissions"], wanted)
        self.assertEqual(set(re.findall(r"secrets\.(\w+)", self.text)), {"GITHUB_TOKEN"})

    def test_every_action_is_pinned_as_the_other_workflows_pin_it(self) -> None:
        others = "".join(
            path.read_text(encoding="utf-8")
            for path in sorted(WORKFLOWS.glob("*.yml"))
            if path.name != "release-image.yml"
        )
        used = re.findall(r"uses: (\S+@[0-9a-f]{40} # \S+)", self.text)
        self.assertEqual(len(used), self.text.count(" uses: "))
        for each in used:
            with self.subTest(each):
                self.assertIn(each, others)

    def test_no_script_holds_an_expression_and_each_stops_at_a_failure(self) -> None:
        for job in self.jobs.values():
            for step in job["steps"]:
                if "run" in step:
                    with self.subTest(step["name"]):
                        self.assertNotIn("${{", step["run"])
                        self.assertTrue(step["run"].startswith("set -euo pipefail\n"))
                        self.assertNotIn("|| true", step["run"])

    def test_the_image_is_built_as_ci_builds_it(self) -> None:
        self.passes("build", "Build eoa-app")
        (call,) = self.called()
        for words in (
            "build --isolation chroot --storage-driver vfs --layers=false",
            "--ignorefile docker/Dockerfile.dockerignore -f docker/Dockerfile",
            f"--label org.opencontainers.image.revision={COMMIT}",
            "--label org.opencontainers.image.source="
            "https://github.com/ntsrigaud/exactly-once-agents",
            f"-t localhost/eoa-app:{COMMIT} .",
        ):
            self.assertIn(words, call)

    def test_a_wrong_ref_commit_or_machine_is_refused(self) -> None:
        name = "Check the commit, the version and the machine"
        self.passes("build", name)
        self.passes("build", name, GITHUB_REF_TYPE="branch", GITHUB_REF_NAME="dev")
        self.passes("build", name, GITHUB_REF_NAME="v1.0.0-rc.1")
        for env in (
            {"COMMIT": "main"},
            {"GITHUB_REF_NAME": "v1"},
            {"GITHUB_REF_NAME": "v1.2.3;x"},
            {"RUNNER_ARCH": "X64"},
        ):
            with self.subTest(env):
                self.assertNotEqual(self.run_step("build", name, **env).returncode, 0)

    def test_each_image_is_pushed_and_its_digest_kept(self) -> None:
        self.passes("build", "Push the image")
        login, push = self.called()
        self.assertIn("login ", login)
        self.assertIn("--password-stdin ghcr.io", login)
        self.assertNotIn(TOKEN, login)
        self.assertTrue(
            push.endswith(f"localhost/eoa-app:{COMMIT} docker://{PACKAGE}:{COMMIT}-arm64"), push
        )
        kept = self.tmp / "runner" / "digest" / "arm64"
        self.assertEqual(kept.read_text(encoding="utf-8"), DIGEST + "\n")

    def test_a_push_without_a_digest_fails(self) -> None:
        self.assertNotEqual(self.run_step("build", "Push the image", STUB_DIGEST="").returncode, 0)

    def test_the_file_for_a_bundle_with_images_has_the_name_the_script_loads(self) -> None:
        self.passes("build", "Save the image as a file")
        (call,) = self.called()
        self.assertTrue(call.endswith(f"/eoa-app-arm64.tar:eoa-app:{COMMIT[:12]}"), call)
        directory = self.tmp / "runner" / "images"
        self.assertEqual([path.name for path in directory.iterdir()], ["eoa-app-arm64.tar.gz"])

    def release(self, **env: str) -> subprocess.CompletedProcess[str]:
        digests = self.tmp / "runner" / "digests"
        digests.mkdir(exist_ok=True)
        for number, arch in enumerate(("arm64", "amd64"), 1):
            digest = "sha256:" + str(number) * 64
            (digests / arch).write_text(digest + "\n", encoding="utf-8")
        return self.run_step("release", "Push the manifest list", **env)

    def test_the_list_holds_both_images_and_is_pushed_under_the_commit_and_the_version(
        self,
    ) -> None:
        done = self.release()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        calls = "\n".join(self.called())
        self.assertIn(f"docker://{PACKAGE}@sha256:{'1' * 64}", calls)
        self.assertIn(f"docker://{PACKAGE}@sha256:{'2' * 64}", calls)
        pushed = [call.rsplit(" ", 1)[1] for call in self.called() if "manifest push" in call]
        self.assertEqual(pushed, [f"docker://{PACKAGE}:{COMMIT}", f"docker://{PACKAGE}:v9.8.7"])
        image = (self.tmp / "runner" / "release" / "IMAGE").read_text(encoding="utf-8")
        self.assertEqual(image, f"{PACKAGE}@{DIGEST}\n")
        summary = (self.tmp / "summary").read_text(encoding="utf-8")
        self.assertIn(f"{PACKAGE}@{DIGEST}", summary)

    def test_a_dispatch_on_a_branch_gives_no_version(self) -> None:
        self.assertEqual(self.release(GITHUB_REF_TYPE="branch").returncode, 0)
        pushed = [call.rsplit(" ", 1)[1] for call in self.called() if "manifest push" in call]
        self.assertEqual(pushed, [f"docker://{PACKAGE}:{COMMIT}"])

    def test_a_list_without_one_of_the_two_machines_is_not_pushed(self) -> None:
        done = self.release(STUB_LIST='{"architecture": "arm64"}')
        self.assertNotEqual(done.returncode, 0)
        self.assertFalse([call for call in self.called() if "manifest push" in call])

    def test_the_login_is_removed_whatever_happened(self) -> None:
        for job in self.jobs:
            with self.subTest(job):
                step = self.step(job, "Remove the login")
                self.assertEqual(step["if"], "always()")
                file = self.tmp / "runner" / "auth.json"
                file.write_text("{}", encoding="utf-8")
                self.passes(job, "Remove the login")
                self.assertFalse(file.exists())


if __name__ == "__main__":
    unittest.main()
