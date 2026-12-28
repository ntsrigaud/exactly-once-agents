"""Runs of the Makefile's Docker targets against a stub `docker`: ticket 1.4, AC1 and AC2, the
native tier's `unit` and `check` (ticket 2.4, AC3), and the configured gates `gate-lint`,
`gate-test` and `coverage`, which build no image, `image-check` and `make it PYTEST_ARGS=...`
(ticket 2b.1, AC1, AC2, AC3 and AC6; ADR 0010).

The stub on PATH logs every call and fails the calls whose arguments contain STUB_FAIL, so
the leftover check of `it-down` and the teardown of `it` are shown to fail loudly without a
broken Docker daemon. No real container, network or volume is touched.
"""

import json
import os
import re
import shutil
import signal
import stat
import subprocess
import tarfile
import tempfile
import tomllib
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

# The stub also plays the image store and the engine's containers: `image inspect` prints the
# id of the image that carries the tag, a stack has the two containers c1 and c2, and `inspect`
# prints the id of the image each of them runs, the tag's unless STUB_RUNNING names others.
STUB = """#!/bin/sh
printf '%s\\n' "$*" >> "$STUB_LOG"
if [ -n "${STUB_FAIL:-}" ]; then
  case "$*" in
    *"$STUB_FAIL"*) echo "stub docker: $* fails" >&2; exit 1 ;;
  esac
fi
id="${STUB_IMAGE_ID-sha256:stub}"
case "$*" in
  "image inspect "*) printf '%s\\n' "$id" ;;
  *" ps --all --quiet") printf '%s\\n' ${STUB_CONTAINERS-c1 c2} ;;
  "inspect --format {{.Image}} "*) printf '%s\\n' ${STUB_RUNNING-$id $id} ;;
esac
exit 0
"""

# A line of its own: make also echoes the recipe, which holds the same words.
CLEAN = "it-down: no container, network or volume of eoa-it-stub remains"


# Before it builds, an image target and a gate stage ask for the buildx plugin, and so for BuildKit
# (tickets 4a.5 and 5.6).
BUILDX_CHECK = "buildx version"
# What docker/pull.sh then asks and does for the base images (ticket 5b.2).
PULL_CALLS = ("version --format ", "image inspect --format {{.Os}}/", "pull ")


def calls_of(log):
    """The calls the stub noted, without the question for buildx and the pulls of the base images
    that a `docker build` follows: that each image build asks for buildx first is shown once, in
    ImageBuildsNeedBuildx, and the pulls are shown in docker/tests/test_make.py."""
    lines = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
    lines = [line for line in lines if not line.startswith(PULL_CALLS)]
    return [
        line
        for at, line in enumerate(lines)
        if line != BUILDX_CHECK or not "".join(lines[at + 1 : at + 2]).startswith("build ")
    ]


class StubDocker(unittest.TestCase):
    """A stub `docker` on PATH and `make <target>` against it."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        bin_dir = Path(self.tmp.name) / "bin"
        bin_dir.mkdir()
        docker = bin_dir / "docker"
        docker.write_text(STUB, encoding="utf-8")
        docker.chmod(docker.stat().st_mode | stat.S_IXUSR)
        self.log = Path(self.tmp.name) / "docker.log"
        # GITHUB_ACTIONS picks where the gates run (ADR 0010): unset unless a test sets it, also
        # when these tests themselves run in a CI job.
        self.env = {key: value for key, value in os.environ.items() if key != "GITHUB_ACTIONS"}
        self.env.update(PATH=f"{bin_dir}{os.pathsep}{os.environ['PATH']}", STUB_LOG=str(self.log))

    def make(self, target, fail="", *variables, root=ROOT, **env):
        env = dict(self.env, STUB_FAIL=fail, **env)
        result = subprocess.run(
            [
                "make",
                "--no-print-directory",
                "-C",
                str(root),
                target,
                "IT_ID=stub",
                "EOA_TAG=stub",
                *variables,
            ],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        result.lines = result.stdout.splitlines()
        calls = calls_of(self.log)
        return result, calls


class StubDockerRuns(StubDocker):
    def test_it_down_passes_when_nothing_remains(self):
        result, calls = self.make("it-down")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(CLEAN, result.lines)
        self.assertTrue(any(" down --volumes --remove-orphans" in call for call in calls))

    def test_it_down_fails_when_a_command_of_the_leftover_check_fails(self):
        for command in ("ps -a", "network ls", "volume ls"):
            with self.subTest(command=command):
                self.log.unlink(missing_ok=True)
                result, calls = self.make("it-down", fail=command)
                self.assertNotEqual(result.returncode, 0, result.stdout)
                self.assertNotIn(CLEAN, result.lines)
                self.assertTrue(any(call.startswith(command) for call in calls), calls)

    def test_it_fails_when_the_leftover_check_fails(self):
        result, _calls = self.make("it", fail="ps -a")
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertNotIn(CLEAN, result.lines)

    def test_it_takes_the_stack_down_when_it_up_fails(self):
        result, calls = self.make("it", fail="up --detach")
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertFalse(any(" exec " in call for call in calls), calls)
        self.assertTrue(any(" down --volumes --remove-orphans" in call for call in calls), calls)
        self.assertIn(CLEAN, result.lines)

    def test_it_takes_the_stack_down_when_the_run_fails(self):
        result, calls = self.make("it", fail="exec -T runner")
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertTrue(any(" down --volumes --remove-orphans" in call for call in calls), calls)
        self.assertIn(CLEAN, result.lines)

    def test_it_passes_when_every_step_passes(self):
        result, calls = self.make("it")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(any(" exec -T runner " in call for call in calls), calls)
        self.assertIn(CLEAN, result.lines)


# The native tier inside eoa-app (ticket 2.4, AC3): the template-allowed `docker run --rm`, the
# hardening of image-check plus no network, and no host path, so no container or tool remains.
NATIVE_RUN = "run --rm --read-only --tmpfs /tmp --cap-drop ALL --network none eoa-app:stub"


class NativeTierTargets(StubDocker):
    def test_unit_and_check_build_the_image_then_run_their_role_in_it(self):
        for target in ("unit", "check"):
            with self.subTest(target=target):
                self.log.unlink(missing_ok=True)
                result, calls = self.make(target)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(len(calls), 2, calls)
                self.assertRegex(calls[0], r"^build -f docker/Dockerfile -t eoa-app:stub \.$")
                self.assertEqual(calls[1], f"{NATIVE_RUN} {target}")

    def test_unit_and_check_fail_when_their_run_fails(self):
        for target in ("unit", "check"):
            with self.subTest(target=target):
                self.log.unlink(missing_ok=True)
                result, calls = self.make(target, fail=f"eoa-app:stub {target}")
                self.assertNotEqual(result.returncode, 0, result.stdout)
                self.assertEqual(calls[-1], f"{NATIVE_RUN} {target}")

    def test_unit_and_check_run_nothing_when_the_image_build_fails(self):
        for target in ("unit", "check"):
            with self.subTest(target=target):
                self.log.unlink(missing_ok=True)
                result, calls = self.make(target, fail="build -f")
                self.assertNotEqual(result.returncode, 0, result.stdout)
                self.assertTrue(calls, "the image build was never attempted")
                self.assertFalse([call for call in calls if call.startswith("run ")], calls)

    def test_unit_and_check_mount_nothing_and_add_no_privilege(self):
        for target in ("unit", "check"):
            with self.subTest(target=target):
                self.log.unlink(missing_ok=True)
                _, calls = self.make(target)
                self.assertTrue(calls, target)
                for call in calls:
                    self.assertNotRegex(
                        call,
                        r"(^| )(-v|--volume|--mount|--privileged|--cap-add|--security-opt"
                        r"|--device|--pid|--userns|--network[ =]host)\b",
                    )

    def test_help_names_unit_and_check(self):
        result, _ = self.make("help")
        self.assertRegex(result.stdout, r"\n  unit +\S")
        self.assertRegex(result.stdout, r"\n  check +\S")


BUILD = r"^build -f docker/Dockerfile -t eoa-app:stub \.$"


class ImageBuildsNeedBuildx(StubDocker):
    """The Dockerfile's `RUN --network=none` is unknown to the legacy builder, which says so only
    after many minutes: a machine without the plugin is told at once (ticket 5.6)."""

    def test_without_buildx_no_image_target_builds_or_starts_anything(self):
        for target in ("image", "image-check", "unit", "check", "it-up", "it", "matrix", "bench"):
            with self.subTest(target=target):
                self.log.unlink(missing_ok=True)
                result, calls = self.make(target, fail=BUILDX_CHECK)
                self.assertNotEqual(result.returncode, 0, result.stdout)
                self.assertEqual(calls, [BUILDX_CHECK])
                said = [line for line in result.stderr.splitlines() if line.startswith("image: ")]
                self.assertEqual(len(said), 1, result.stderr)
                for words in ("BuildKit", "`docker buildx version` failed", "README.md"):
                    self.assertIn(words, said[0])

    def test_with_buildx_the_build_follows_the_question(self):
        self.make("image")
        first, *between, last = self.log.read_text(encoding="utf-8").splitlines()
        self.assertEqual(first, BUILDX_CHECK)
        self.assertEqual(last, "build -f docker/Dockerfile -t eoa-app:stub .")
        self.assertEqual([call for call in between if not call.startswith(PULL_CALLS)], [])


class ImageAndItTargets(StubDocker):
    def test_image_check_builds_the_image_it_checks(self):
        # #70: the image of the checkout, never whatever carries the tag.
        result, calls = self.make("image-check")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertRegex(calls[0], BUILD)
        self.assertEqual([call.split()[-1] for call in calls[1:]], ["versions", "hello"])

    def test_image_check_runs_nothing_when_the_build_fails(self):
        result, calls = self.make("image-check", "build -f")
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertFalse([call for call in calls if call.startswith("run ")], calls)

    def test_it_passes_pytest_args_to_the_it_role(self):
        # #52: PYTEST_ARGS reach pytest in the runner, after the role's own arguments.
        result, calls = self.make("it", "", "PYTEST_ARGS=-k repro -v")
        self.assertEqual(result.returncode, 0, result.stderr)
        runs = [call for call in calls if " exec -T runner " in call]
        self.assertEqual(len(runs), 1, calls)
        self.assertTrue(
            runs[0].endswith(" exec -T runner /app/docker/entrypoint.sh it -k repro -v"), runs[0]
        )

    def test_it_without_pytest_args_runs_the_role_alone(self):
        result, calls = self.make("it")
        self.assertEqual(result.returncode, 0, result.stderr)
        runs = [call for call in calls if " exec -T runner " in call]
        self.assertEqual(len(runs), 1, calls)
        self.assertTrue(runs[0].endswith(" exec -T runner /app/docker/entrypoint.sh it"), runs[0])


# `make matrix` and `make cell` (ticket 3.2, AC4 and AC5). This stub also plays the runner: the
# archive call prints a tar archive. The harness's call reads nothing: the matrix file is the
# image's, never the checkout's on standard input.
# The start of the stack writes the EOA_IMAGE_ID it was given to STUB_UP_ENV, since the log
# holds arguments only.
# A stopped run (ticket 4a.1, #98, AC2): the call whose arguments contain STUB_SIGNAL_AT sends
# STUB_SIGNAL to the shell that runs the recipe, its parent, as a terminal or a supervisor
# would while that call runs, and fails. STUB_LEFTOVER is what `docker ps -a` lists: the
# containers a stopped run left; STUB_LEFT_NETWORKS and STUB_LEFT_VOLUMES are what
# `docker network ls` and `docker volume ls` list (#98, AC8). The recipe asks for all three
# before its stack starts and after it is down: STUB_FAIL_ONCE_DOWN fails a call as STUB_FAIL
# does, but only once the stack was taken down, so the check after the teardown alone.
# The call whose arguments contain STUB_TURN_AT makes the directory STUB_TURN: the turn of a
# prefix, taken by another copy while this shard runs (#98, AC9: one that is there before
# the shard starts is refused then). The archive call also lists the directory of temporary
# files into STUB_SEEN, where the recipe's archive is while that call runs.
MATRIX_STUB = STUB.replace(
    "exit 0\n",
    """if [ -n "${STUB_SIGNAL_AT:-}" ]; then
  case "$*" in
    *"$STUB_SIGNAL_AT"*) kill -s "$STUB_SIGNAL" "$PPID"; exit 1 ;;
  esac
fi
if [ -n "${STUB_TURN_AT:-}" ]; then
  case "$*" in
    *"$STUB_TURN_AT"*) mkdir -p "$STUB_TURN" ;;
  esac
fi
if [ -n "${STUB_FAIL_ONCE_DOWN:-}" ] && grep -q -- " down --volumes" "$STUB_LOG"; then
  case "$*" in
    *"$STUB_FAIL_ONCE_DOWN"*) echo "stub docker: $* fails" >&2; exit 1 ;;
  esac
fi
case "$*" in
  *" tar -C "*) [ -z "${STUB_SEEN:-}" ] || ls "${TMPDIR:-/tmp}" > "$STUB_SEEN"; cat "$STUB_TAR" ;;
  *" up --detach "*) printf 'EOA_IMAGE_ID=%s\\n' "${EOA_IMAGE_ID-unset}" >> "$STUB_UP_ENV" ;;
  "ps -a "*) [ -z "${STUB_LEFTOVER:-}" ] || printf '%s\\n' "$STUB_LEFTOVER" ;;
  "network ls "*) [ -z "${STUB_LEFT_NETWORKS:-}" ] || printf '%s\\n' "$STUB_LEFT_NETWORKS" ;;
  "volume ls "*) [ -z "${STUB_LEFT_VOLUMES:-}" ] || printf '%s\\n' "$STUB_LEFT_VOLUMES" ;;
esac
exit 0
""",
)
MX_CLEAN = "it-down: no container, network or volume of eoa-mx-stub-1of1 remains"
# What the recipe asks the engine once the stack is up: its containers, then the image of each.
CONTAINERS = " ps --all --quiet"
RUNNING = "inspect --format {{.Image}} c1 c2"
RUN_ID = "p1-w1-sync-none-T4-s000"
# A run directory a shard that stopped midway leaves: no verdict.json.
HALF_RUN_ID = "p1-w1-sync-none-T4-s001"
# Runs of another shard of the same execution.
OTHER_RUN_ID = "p1-w1-sync-none-none-s000"
THIRD_RUN_ID = "p1-w1-sync-none-none-s001"
IMAGE_ID = "sha256:" + "5b5fe805d367f8f5" * 4
INSPECT = "image inspect --format {{.Id}} eoa-app:stub"
HARNESS = " exec -T runner /app/docker/entrypoint.sh matrix "
ARCHIVE = " exec -T runner tar -C /tmp/eoa-harness/experiments/runs -cf - ."
DOWN = " down --volumes --remove-orphans"
# What the recipe asks the engine before it starts a stack: the containers of the project,
# then, when it has none, its networks and its volumes.
LEFT = "ps -a -q --filter label=com.docker.compose.project=eoa-mx-stub-"
LEFT_NETWORKS = "network ls -q --filter label=com.docker.compose.project=eoa-mx-stub-"
LEFT_VOLUMES = "volume ls -q --filter label=com.docker.compose.project=eoa-mx-stub-"


class MatrixStub(StubDocker):
    """The stub that also plays the runner, what a shard left in it, and `make matrix`."""

    def setUp(self):
        super().setUp()
        tmp = Path(self.tmp.name)
        docker = tmp / "bin" / "docker"
        docker.write_text(MATRIX_STUB, encoding="utf-8")
        # What the runner holds after a shard: a run directory and the shard's aggregate.
        self.runs = tmp / "in-the-runner"
        (self.runs / RUN_ID).mkdir(parents=True)
        (self.runs / RUN_ID / "verdict.json").write_text('{"duplicates": 1}\n', encoding="utf-8")
        (self.runs / "p1-cells-1of1.csv").write_text("workload,durability\n", encoding="utf-8")
        self.archive = tmp / "runs.tar"
        self.pack()
        self.out = tmp / "out" / "runs"
        self.up_env = tmp / "up.env"
        # The recipe makes its archive in TMPDIR: a directory of this test alone, so what
        # `archives()` sees is never the archive of another run on the host (#98, AC10).
        self.temporary = tmp / "tmp"
        self.temporary.mkdir()
        self.env.update(
            STUB_TAR=str(self.archive),
            STUB_IMAGE_ID=IMAGE_ID,
            STUB_UP_ENV=str(self.up_env),
            TMPDIR=str(self.temporary),
        )

    def archives(self):
        """The archives the recipes of this test have in their directory of temporary files."""
        return set(self.temporary.glob("eoa-runs.*"))

    def pack(self):
        with tarfile.open(self.archive, "w") as archive:
            archive.add(self.runs, arcname=".")

    def runner_of(self, label, files):
        """The archive of another runner: `files` maps each path under its runs to its text."""
        runs = Path(self.tmp.name) / f"in-the-runner-{label}"
        for name, text in files.items():
            (runs / name).parent.mkdir(parents=True, exist_ok=True)
            (runs / name).write_text(text, encoding="utf-8")
        packed = Path(self.tmp.name) / f"runs-{label}.tar"
        with tarfile.open(packed, "w") as archive:
            archive.add(runs, arcname=".")
        return str(packed)

    def matrix(self, target="matrix", fail="", *variables, **env):
        # One execution, under the prefix p1, unless the test names another or none.
        prefix = (
            () if any(each.startswith("RUN_PREFIX=") for each in variables) else ("RUN_PREFIX=p1",)
        )
        return self.make(target, fail, f"RUNS_OUT={self.out}", *prefix, *variables, **env)

    def copied(self):
        return (
            sorted(str(path.relative_to(self.out)) for path in self.out.rglob("*"))
            if self.out.exists()
            else []
        )

    def text(self, name):
        return (self.out / name).read_text(encoding="utf-8")

    def unplaced(self, label="1of1"):
        """The directories that keep a shard's copy the recipe refused to move, whole."""
        return sorted(self.out.glob(f"p1.unplaced-{label}.*"))

    def held(self, directory):
        return sorted(str(path.relative_to(directory)) for path in directory.rglob("*"))

    def recipe_status(self, result):
        """The status the recipe ended with, which make names: `Error <n>`."""
        return [
            int(status)
            for status in re.findall(
                r"(?m)^make(?:\[\d+\])?: \*\*\* .* Error (\d+)$", result.stderr
            )
        ]


class MatrixTargets(MatrixStub):
    def test_matrix_runs_the_shard_in_the_runner_of_a_stack_of_its_own(self):
        result, calls = self.matrix("matrix", "", "MATRIX=smoke", "SHARD=3/8", "RUN_PREFIX=p1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertRegex(calls[0], BUILD)
        compose = "compose -p eoa-mx-stub-3of8 -f deploy/compose.yaml"
        self.assertEqual(
            calls[1:11],
            [
                f"{LEFT}3of8",
                f"{LEFT_NETWORKS}3of8",
                f"{LEFT_VOLUMES}3of8",
                INSPECT,
                f"{compose} up --detach --wait --wait-timeout 180",
                f"{compose}{CONTAINERS}",
                RUNNING,
                f"{compose}{HARNESS}smoke --shard 3/8 --prefix p1",
                f"{compose}{ARCHIVE}",
                f"{compose}{DOWN}",
            ],
        )
        self.assertIn(MX_CLEAN.replace("1of1", "3of8"), result.lines)

    # The image digest (ticket 3.2, the story): read from the image that was just built, and
    # given to the stack's start, where deploy/compose.yaml hands it to the runner.
    def test_the_stack_starts_with_the_id_of_the_image_just_built(self):
        for target in ("matrix", "cell", "it", "it-up"):
            with self.subTest(target=target):
                self.log.unlink(missing_ok=True)
                self.up_env.unlink(missing_ok=True)
                result, calls = self.matrix(target, "", "CELL=sync/none/T4", f"RUN_PREFIX={target}")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertRegex(calls[0], BUILD)
                # `matrix` and `cell` first ask for the containers, the networks and the
                # volumes a stopped run left.
                asked = [
                    call
                    for call in calls[1:4]
                    if call.startswith((LEFT, LEFT_NETWORKS, LEFT_VOLUMES))
                ]
                self.assertEqual(len(asked), 0 if target.startswith("it") else 3, calls)
                self.assertEqual(calls[1 + len(asked)], INSPECT)
                self.assertIn(" up --detach ", calls[2 + len(asked)])
                self.assertEqual(
                    self.up_env.read_text(encoding="utf-8"), f"EOA_IMAGE_ID={IMAGE_ID}\n"
                )

    def test_the_stack_does_not_start_when_the_image_id_cannot_be_read(self):
        result, calls = self.matrix("matrix", "image inspect")
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertEqual(self.recipe_status(result), [3])
        self.assertFalse(any(" up --detach " in call or " exec " in call for call in calls), calls)
        self.assertFalse(self.up_env.exists())
        self.assertIn(MX_CLEAN, result.lines)

    # The id is read from the tag before the stack starts, and the tag may name another image
    # by the time Compose creates the containers (a second build of the same commit). So the
    # recipe compares, once the stack is up, the image every container runs with the id the
    # runner was given, and runs nothing on a stack that differs (review of 6382e1f).
    def test_every_container_of_the_stack_runs_the_image_whose_id_the_runner_was_given(self):
        for target in ("matrix", "cell", "it", "it-up"):
            with self.subTest(target=target):
                self.log.unlink(missing_ok=True)
                result, calls = self.matrix(target, "", "CELL=sync/none/T4", f"RUN_PREFIX={target}")
                self.assertEqual(result.returncode, 0, result.stderr)
                up = next(index for index, call in enumerate(calls) if " up --detach " in call)
                self.assertTrue(calls[up + 1].endswith(CONTAINERS), calls)
                self.assertEqual(calls[up + 2], RUNNING)
                project = "eoa-it-stub" if target.startswith("it") else "eoa-mx-stub-1of1"
                self.assertIn(
                    f"image: the 2 containers of {project} run {IMAGE_ID}, "
                    "the id given to the runner",
                    result.lines,
                )

    def test_a_stack_that_runs_another_image_runs_no_shard(self):
        other = "sha256:" + "0123456789abcdef" * 4
        for target in ("matrix", "cell"):
            with self.subTest(target=target):
                self.log.unlink(missing_ok=True)
                result, calls = self.matrix(
                    target,
                    "",
                    "CELL=sync/none/T4",
                    f"RUN_PREFIX={target}",
                    STUB_RUNNING=f"{IMAGE_ID} {other}",
                )
                self.assertNotEqual(result.returncode, 0, result.stdout)
                # Status 2: the shard could not be run. No run was made, nothing was copied.
                self.assertEqual(self.recipe_status(result), [2])
                self.assertIn(
                    f"image: eoa-mx-stub-1of1 does not run the image whose id its "
                    f"runner was given, {IMAGE_ID}: a container runs {other}",
                    result.stderr,
                )
                self.assertFalse(any(" exec " in call for call in calls), calls)
                self.assertEqual(self.copied(), [])
                self.assertTrue(any(DOWN in call for call in calls), calls)
                self.assertIn(MX_CLEAN, result.lines)

    def test_the_integration_run_does_not_start_on_a_stack_of_another_image(self):
        other = "sha256:" + "0123456789abcdef" * 4
        for target in ("it", "it-up"):
            with self.subTest(target=target):
                self.log.unlink(missing_ok=True)
                result, calls = self.matrix(target, "", STUB_RUNNING=f"{other} {other}")
                self.assertNotEqual(result.returncode, 0, result.stdout)
                self.assertIn("does not run the image whose id its runner was given", result.stderr)
                self.assertFalse(any(" exec " in call for call in calls), calls)
                # `it` takes its stack down, as after any failure; `it-up` leaves it to see.
                self.assertEqual(any(DOWN in call for call in calls), target == "it", calls)

    def test_a_stack_whose_images_cannot_be_read_runs_no_shard(self):
        for fail, env in (
            (CONTAINERS.strip(), {}),
            ("inspect --format {{.Image}}", {}),
            ("", {"STUB_CONTAINERS": ""}),
        ):
            with self.subTest(fail=fail, env=env):
                self.log.unlink(missing_ok=True)
                result, calls = self.matrix("matrix", fail, f"RUN_PREFIX=p{len(fail)}", **env)
                self.assertEqual(self.recipe_status(result), [2])
                self.assertFalse(any(" exec " in call for call in calls), calls)
                self.assertIn(MX_CLEAN, result.lines)

    def test_the_harness_is_given_no_matrix_file(self):
        # The image's own experiments/matrix.yaml is the harness's default: no call names a
        # file, and no variable of make puts one back.
        for target, variables in (
            ("matrix", ("RUN_PREFIX=a",)),
            ("cell", ("CELL=sync/none/T4", "RUN_PREFIX=b")),
            ("matrix", ("MATRIX_FILE=/elsewhere/matrix.yaml",)),
        ):
            with self.subTest(target=target, variables=variables):
                self.log.unlink(missing_ok=True)
                result, calls = self.matrix(target, "", *variables)
                self.assertEqual(result.returncode, 0, result.stderr)
                for call in calls:
                    self.assertNotIn("--file", call)
                    self.assertNotIn("matrix.yaml", call)
                    self.assertNotIn("stdin", call)

    def test_matrix_copies_the_run_directories_and_the_aggregate_to_the_host(self):
        result, _ = self.matrix()
        self.assertEqual(result.returncode, 0, result.stderr)
        # Under the execution's own directory, named after its prefix.
        self.assertEqual(
            self.copied(),
            ["p1", "p1/p1-cells-1of1.csv", f"p1/{RUN_ID}", f"p1/{RUN_ID}/verdict.json"],
        )

    def test_matrix_without_a_prefix_names_the_execution_after_the_utc_time(self):
        # The recipe takes the prefix the harness would, so the host's directory and the run
        # ids carry the same one.
        result, calls = self.matrix("matrix", "", "RUN_PREFIX=")
        self.assertEqual(result.returncode, 0, result.stderr)
        run = [call for call in calls if HARNESS in call]
        self.assertEqual(len(run), 1, calls)
        found = re.fullmatch(
            rf".*{HARNESS}baseline --shard 1/1 --prefix (\d{{8}}T\d{{6}}Z)", run[0]
        )
        self.assertIsNotNone(found, run[0])
        self.assertEqual([path.name for path in self.out.iterdir()], [found.group(1)])

    def test_two_executions_never_share_a_directory(self):
        for prefix in ("p1", "p2"):
            result, _ = self.matrix("matrix", "", f"RUN_PREFIX={prefix}")
            self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(sorted(path.name for path in self.out.iterdir()), ["p1", "p2"])
        self.assertTrue((self.out / "p2" / RUN_ID / "verdict.json").is_file())

    def test_a_prefix_whose_shard_is_there_already_is_refused_before_the_stack_starts(self):
        result, _ = self.matrix()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.log.unlink()
        again, calls = self.matrix()
        self.assertNotEqual(again.returncode, 0, again.stdout)
        self.assertEqual(self.recipe_status(again), [2])
        self.assertIn("a prefix names one execution", again.stderr)
        self.assertFalse([call for call in calls if call.startswith("compose ")], calls)
        # Another shard of the same execution shares the directory, with runs of its own.
        other, _ = self.matrix(
            "matrix",
            "",
            "SHARD=2/2",
            STUB_TAR=self.runner_of(
                "2of2",
                {
                    f"{OTHER_RUN_ID}/verdict.json": '{"duplicates": 0}\n',
                    "p1-cells-2of2.csv": "workload,durability\n",
                },
            ),
        )
        self.assertEqual(other.returncode, 0, other.stderr)
        self.assertEqual(
            self.copied(),
            [
                "p1",
                "p1/p1-cells-1of1.csv",
                "p1/p1-cells-2of2.csv",
                f"p1/{RUN_ID}",
                f"p1/{RUN_ID}/verdict.json",
                f"p1/{OTHER_RUN_ID}",
                f"p1/{OTHER_RUN_ID}/verdict.json",
            ],
        )

    # A shard's runs are unpacked into a directory of its own and moved from there, one whole
    # run directory at a time: the recipe looks at nothing another shard put under the prefix,
    # and never writes over a name that is there (PR #93, review of 6382e1f, finding 1).
    def test_a_shard_never_touches_what_another_shard_of_the_execution_left(self):
        # What another shard of the same execution has under the prefix while this one copies:
        # a run directory still without its verdict, and one that has it.
        (self.out / "p1" / OTHER_RUN_ID).mkdir(parents=True)
        (self.out / "p1" / OTHER_RUN_ID / "config.json").write_text("theirs\n", encoding="utf-8")
        (self.out / "p1" / THIRD_RUN_ID).mkdir()
        (self.out / "p1" / THIRD_RUN_ID / "verdict.json").write_text("theirs\n", encoding="utf-8")
        result, _ = self.matrix()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn(OTHER_RUN_ID, result.stderr)
        self.assertEqual(
            self.copied(),
            [
                "p1",
                "p1/p1-cells-1of1.csv",
                f"p1/{RUN_ID}",
                f"p1/{RUN_ID}/verdict.json",
                f"p1/{OTHER_RUN_ID}",
                f"p1/{OTHER_RUN_ID}/config.json",
                f"p1/{THIRD_RUN_ID}",
                f"p1/{THIRD_RUN_ID}/verdict.json",
            ],
        )
        self.assertEqual(self.text(f"p1/{OTHER_RUN_ID}/config.json"), "theirs\n")
        self.assertEqual(self.text(f"p1/{THIRD_RUN_ID}/verdict.json"), "theirs\n")

    def test_two_shards_of_one_execution_copy_side_by_side(self):
        # Both recipes run at once under one prefix, each with its runner's archive: a finished
        # run and its aggregate, and in shard 2 also a run that has no verdict.
        archives = {
            "1/2": self.runner_of(
                "1of2",
                {
                    f"{RUN_ID}/config.json": "one\n",
                    f"{RUN_ID}/verdict.json": "one\n",
                    "p1-cells-1of2.csv": "one\n",
                },
            ),
            "2/2": self.runner_of(
                "2of2",
                {
                    f"{OTHER_RUN_ID}/config.json": "two\n",
                    f"{OTHER_RUN_ID}/verdict.json": "two\n",
                    f"{HALF_RUN_ID}/config.json": "two\n",
                    "p1-cells-2of2.csv": "two\n",
                },
            ),
        }
        with ThreadPoolExecutor(max_workers=2) as pool:
            made = [
                pool.submit(self.matrix, "matrix", "", f"SHARD={shard}", STUB_TAR=archive)
                for shard, archive in archives.items()
            ]
            results = [each.result()[0] for each in made]
        for result in results:
            self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            self.copied(),
            [
                "p1",
                "p1.incomplete",
                f"p1.incomplete/{HALF_RUN_ID}",
                f"p1.incomplete/{HALF_RUN_ID}/config.json",
                "p1/p1-cells-1of2.csv",
                "p1/p1-cells-2of2.csv",
                f"p1/{RUN_ID}",
                f"p1/{RUN_ID}/config.json",
                f"p1/{RUN_ID}/verdict.json",
                f"p1/{OTHER_RUN_ID}",
                f"p1/{OTHER_RUN_ID}/config.json",
                f"p1/{OTHER_RUN_ID}/verdict.json",
            ],
        )
        for name, text in (
            (f"p1/{RUN_ID}/config.json", "one\n"),
            (f"p1/{RUN_ID}/verdict.json", "one\n"),
            (f"p1/{OTHER_RUN_ID}/config.json", "two\n"),
            (f"p1/{OTHER_RUN_ID}/verdict.json", "two\n"),
            (f"p1.incomplete/{HALF_RUN_ID}/config.json", "two\n"),
        ):
            self.assertEqual(self.text(name), text, name)

    def test_a_prefix_used_again_after_a_shard_stopped_midway_is_refused(self):
        # The first attempt stopped midway: one judged run, one without a verdict, no aggregate,
        # so nothing refuses the second attempt before its stack starts.
        first = self.runner_of(
            "first",
            {
                f"{RUN_ID}/config.json": "first\n",
                f"{RUN_ID}/verdict.json": "first\n",
                f"{HALF_RUN_ID}/config.json": "first\n",
            },
        )
        result, _ = self.matrix("matrix", "entrypoint.sh matrix", STUB_TAR=first)
        self.assertEqual(self.recipe_status(result), [1])
        before = [
            "p1",
            "p1.incomplete",
            f"p1.incomplete/{HALF_RUN_ID}",
            f"p1.incomplete/{HALF_RUN_ID}/config.json",
            f"p1/{RUN_ID}",
            f"p1/{RUN_ID}/config.json",
            f"p1/{RUN_ID}/verdict.json",
        ]
        self.assertEqual(self.copied(), before)
        # The second attempt makes the same run ids, whole this time.
        second = self.runner_of(
            "second",
            {
                f"{RUN_ID}/config.json": "second\n",
                f"{RUN_ID}/verdict.json": "second\n",
                f"{HALF_RUN_ID}/config.json": "second\n",
                f"{HALF_RUN_ID}/verdict.json": "second\n",
                "p1-cells-1of1.csv": "second\n",
            },
        )
        again, calls = self.matrix("matrix", "", STUB_TAR=second)
        self.assertNotEqual(again.returncode, 0, again.stdout)
        self.assertEqual(self.recipe_status(again), [3])
        self.assertIn(f"matrix: {self.out}/p1/{RUN_ID} is there already", again.stderr)
        self.assertIn(
            f"matrix: {self.out}/p1.incomplete/{HALF_RUN_ID} is there already", again.stderr
        )
        self.assertIn("a prefix is used once", again.stderr)
        # Both copies are whole: the first where it was, the second in a directory of its own,
        # which the recipe names.
        kept = self.unplaced()
        self.assertEqual(len(kept), 1, self.copied())
        self.assertIn(str(kept[0]), again.stderr)
        self.assertEqual(
            self.held(kept[0]),
            [
                "p1-cells-1of1.csv",
                RUN_ID,
                f"{RUN_ID}/config.json",
                f"{RUN_ID}/verdict.json",
                HALF_RUN_ID,
                f"{HALF_RUN_ID}/config.json",
                f"{HALF_RUN_ID}/verdict.json",
            ],
        )
        self.assertEqual(
            (kept[0] / RUN_ID / "verdict.json").read_text(encoding="utf-8"), "second\n"
        )
        self.assertEqual(
            [name for name in self.copied() if not name.startswith(kept[0].name)], before
        )
        for name in (
            f"p1/{RUN_ID}/config.json",
            f"p1/{RUN_ID}/verdict.json",
            f"p1.incomplete/{HALF_RUN_ID}/config.json",
        ):
            self.assertEqual(self.text(name), "first\n", name)
        self.assertTrue(any(DOWN in call for call in calls), calls)
        self.assertIn(MX_CLEAN, again.lines)

    def test_two_matrices_under_one_prefix_never_overwrite_a_shared_cells_run(self):
        # `sync/none/T4` is a cell of smoke and of baseline: under one prefix both give its
        # runs the same ids. Another shard label passes the refusal before the stack starts.
        result, _ = self.matrix("matrix", "", "MATRIX=smoke")
        self.assertEqual(result.returncode, 0, result.stderr)
        placed = self.copied()
        other = self.runner_of(
            "baseline",
            {
                f"{RUN_ID}/verdict.json": '{"duplicates": 2}\n',
                f"{OTHER_RUN_ID}/verdict.json": '{"duplicates": 0}\n',
                "p1-cells-1of2.csv": "baseline\n",
            },
        )
        again, _ = self.matrix("matrix", "", "MATRIX=baseline", "SHARD=1/2", STUB_TAR=other)
        self.assertEqual(self.recipe_status(again), [3])
        self.assertIn(f"matrix: {self.out}/p1/{RUN_ID} is there already", again.stderr)
        self.assertEqual(self.text(f"p1/{RUN_ID}/verdict.json"), '{"duplicates": 1}\n')
        # Nothing of the refused shard is among the results, not even the run that is new.
        kept = self.unplaced("1of2")
        self.assertEqual(len(kept), 1, self.copied())
        self.assertEqual(
            [name for name in self.copied() if not name.startswith(kept[0].name)], placed
        )
        self.assertEqual(
            (kept[0] / RUN_ID / "verdict.json").read_text(encoding="utf-8"), '{"duplicates": 2}\n'
        )
        self.assertTrue((kept[0] / OTHER_RUN_ID / "verdict.json").is_file())
        self.assertTrue((kept[0] / "p1-cells-1of2.csv").is_file())

    def test_an_aggregate_that_is_there_already_is_never_overwritten(self):
        result, _ = self.matrix()
        self.assertEqual(result.returncode, 0, result.stderr)
        # A runner that holds an aggregate of that name, under a shard label of its own.
        other = self.runner_of(
            "same-aggregate",
            {
                f"{OTHER_RUN_ID}/verdict.json": '{"duplicates": 0}\n',
                "p1-cells-1of1.csv": "another\n",
            },
        )
        again, _ = self.matrix("matrix", "", "SHARD=2/2", STUB_TAR=other)
        self.assertEqual(self.recipe_status(again), [3])
        self.assertIn(f"matrix: {self.out}/p1/p1-cells-1of1.csv is there already", again.stderr)
        self.assertEqual(self.text("p1/p1-cells-1of1.csv"), "workload,durability\n")
        self.assertFalse((self.out / "p1" / OTHER_RUN_ID).exists())
        kept = self.unplaced("2of2")
        self.assertEqual(len(kept), 1, self.copied())
        self.assertEqual((kept[0] / "p1-cells-1of1.csv").read_text(encoding="utf-8"), "another\n")

    def test_a_copy_that_cannot_take_its_turn_moves_nothing(self):
        # Two copies under one prefix move their runs one after the other: <prefix>.lock is
        # the turn. One that another copy took while this shard ran, and was killed holding,
        # fails the copy, which keeps its runs whole.
        result, _ = self.matrix(
            "matrix",
            "",
            "COPY_TURN_WAIT=1",
            STUB_TURN_AT="entrypoint.sh matrix",
            STUB_TURN=str(self.out / "p1.lock"),
        )
        self.assertEqual(self.recipe_status(result), [3])
        self.assertIn(f"matrix: {self.out}/p1.lock", result.stderr)
        # #98, AC2: the run after a stopped one says exactly what to remove, and how.
        self.assertIn(f"remove it with: rmdir {self.out}/p1.lock", result.stderr)
        self.assertTrue((self.out / "p1.lock").is_dir())
        self.assertFalse((self.out / "p1" / RUN_ID).exists())
        kept = self.unplaced()
        self.assertEqual(len(kept), 1, self.copied())
        self.assertIn(str(kept[0]), result.stderr)
        self.assertEqual(
            self.held(kept[0]), ["p1-cells-1of1.csv", RUN_ID, f"{RUN_ID}/verdict.json"]
        )
        self.assertIn(MX_CLEAN, result.lines)

    def test_a_copy_leaves_neither_its_own_directory_nor_its_turn_behind(self):
        for fail in ("", "entrypoint.sh matrix"):
            with self.subTest(fail=fail):
                self.matrix("matrix", fail, f"RUN_PREFIX=p{len(fail)}")
        self.assertEqual(sorted(path.name for path in self.out.iterdir()), ["p0", "p20"])

    def test_a_run_directory_without_a_verdict_is_kept_apart_from_the_results(self):
        # A shard that stopped midway leaves a half-written run directory in the runner. It is
        # no result: it goes to <prefix>.incomplete/, and the target fails.
        (self.runs / HALF_RUN_ID).mkdir()
        (self.runs / HALF_RUN_ID / "config.json").write_text("{}\n", encoding="utf-8")
        self.pack()
        result, _ = self.matrix("matrix", "entrypoint.sh matrix")
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn(f"matrix: {HALF_RUN_ID} has no verdict.json", result.stderr)
        self.assertEqual(
            self.copied(),
            [
                "p1",
                "p1.incomplete",
                f"p1.incomplete/{HALF_RUN_ID}",
                f"p1.incomplete/{HALF_RUN_ID}/config.json",
                "p1/p1-cells-1of1.csv",
                f"p1/{RUN_ID}",
                f"p1/{RUN_ID}/verdict.json",
            ],
        )
        self.assertIn(MX_CLEAN, result.lines)

    def test_a_run_directory_with_an_empty_verdict_is_kept_apart_from_the_results(self):
        # #98, AC11 (from the review of PR #128). A harness killed between opening
        # verdict.json and writing it leaves the file empty. The copy looked for the file
        # alone, and placed such a run among the results, where the aggregate of the
        # execution then fails on it. An empty verdict.json is no verdict: the run goes to
        # <prefix>.incomplete/ with what it holds, as one without the file does.
        (self.runs / HALF_RUN_ID).mkdir()
        (self.runs / HALF_RUN_ID / "config.json").write_text("{}\n", encoding="utf-8")
        (self.runs / HALF_RUN_ID / "verdict.json").write_text("", encoding="utf-8")
        self.pack()
        result, _ = self.matrix("matrix", "entrypoint.sh matrix")
        self.assertEqual(self.recipe_status(result), [1])
        self.assertIn(f"matrix: {HALF_RUN_ID} has no verdict.json, or an empty one", result.stderr)
        self.assertEqual(
            self.copied(),
            [
                "p1",
                "p1.incomplete",
                f"p1.incomplete/{HALF_RUN_ID}",
                f"p1.incomplete/{HALF_RUN_ID}/config.json",
                f"p1.incomplete/{HALF_RUN_ID}/verdict.json",
                "p1/p1-cells-1of1.csv",
                f"p1/{RUN_ID}",
                f"p1/{RUN_ID}/verdict.json",
            ],
        )
        self.assertEqual(self.text(f"p1.incomplete/{HALF_RUN_ID}/verdict.json"), "")
        self.assertNotIn(f"matrix: {RUN_ID} ", result.stderr)

    def test_cell_runs_one_cell_of_the_baseline_matrix(self):
        result, calls = self.matrix("cell", "", "CELL=sync/none/T4")
        self.assertEqual(result.returncode, 0, result.stderr)
        run = [call for call in calls if HARNESS in call]
        self.assertEqual(len(run), 1, calls)
        self.assertTrue(
            run[0].endswith(f"{HARNESS}baseline --shard 1/1 --prefix p1 --cell sync/none/T4"),
            run[0],
        )
        self.assertIn(MX_CLEAN, result.lines)
        self.assertIn(f"p1/{RUN_ID}", self.copied())

    def test_cell_without_a_cell_fails_before_anything_runs(self):
        result, calls = self.matrix("cell")
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("CELL=", result.stderr)
        self.assertEqual(calls, [])

    def test_a_failing_shard_fails_the_target_and_its_runs_are_still_copied(self):
        # Status 1 of the harness: a run off its cell's expectation, the evidence one wants.
        result, calls = self.matrix("matrix", "entrypoint.sh matrix")
        self.assertNotEqual(result.returncode, 0, result.stdout)
        # The stub's failing call ends with 1, as the harness does for such a run.
        self.assertEqual(self.recipe_status(result), [1])
        self.assertIn(f"p1/{RUN_ID}", self.copied())
        self.assertTrue(any(DOWN in call for call in calls), calls)
        self.assertIn(MX_CLEAN, result.lines)

    # Status 1 is the harness's alone (a run off its expectation, or failed): whatever the
    # recipe itself fails at ends with 3.
    def test_a_failing_copy_fails_the_target(self):
        result, _calls = self.matrix("matrix", "tar -C")
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertEqual(self.recipe_status(result), [3])
        self.assertIn("matrix: the runs of this shard were not copied", result.stderr)
        self.assertEqual(self.copied(), [])
        self.assertIn(MX_CLEAN, result.lines)

    def test_the_stack_is_taken_down_when_it_does_not_start(self):
        result, calls = self.matrix("matrix", "up --detach")
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertEqual(self.recipe_status(result), [3])
        self.assertFalse(any(" exec " in call for call in calls), calls)
        self.assertTrue(any(DOWN in call for call in calls), calls)
        self.assertIn(MX_CLEAN, result.lines)

    def test_matrix_fails_when_the_leftover_check_fails(self):
        # A command of the check after the stack is down. The recipe asks the same three
        # before the stack starts (InterruptedMatrix, below), where each then passes.
        result, calls = self.matrix("matrix", "", STUB_FAIL_ONCE_DOWN="network ls")
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertEqual(self.recipe_status(result), [3])
        self.assertTrue(any(DOWN in call for call in calls), calls)
        self.assertNotIn(MX_CLEAN, result.lines)

    def test_matrix_runs_nothing_when_the_image_build_fails(self):
        result, calls = self.matrix("matrix", "build -f")
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertFalse([call for call in calls if call.startswith("compose ")], calls)

    def test_matrix_and_cell_mount_nothing_and_add_no_privilege(self):
        for target in ("matrix", "cell"):
            with self.subTest(target=target):
                self.log.unlink(missing_ok=True)
                _, calls = self.matrix(target, "", "CELL=sync/none/T4", f"RUN_PREFIX={target}")
                self.assertTrue(any(HARNESS in call for call in calls), calls)
                for call in calls:
                    self.assertNotRegex(
                        call,
                        r"(^| )(-v|--volume|--mount|--privileged|--cap-add|--security-opt"
                        r"|--device|--pid|--userns|--network[ =]host)\b",
                    )

    def test_matrix_leaves_no_archive_behind(self):
        seen = Path(self.tmp.name) / "seen"
        for prefix, fail in (("a", ""), ("b", "tar -C")):
            self.matrix("matrix", fail, f"RUN_PREFIX={prefix}", STUB_SEEN=str(seen))
            self.assertEqual(self.archives(), set())
        # The archive was there, in the directory the test looks in, while the shard that
        # passed was copied: the comparison above is not one of two empty listings.
        self.assertRegex(seen.read_text(encoding="utf-8"), r"\Aeoa-runs\.\w{6}\n\Z")

    def test_help_names_matrix_and_cell(self):
        result, _ = self.make("help")
        self.assertRegex(result.stdout, r"\n  matrix +\S")
        self.assertRegex(result.stdout, r"\n  cell +\S")

    def test_help_says_that_a_prefix_is_used_once(self):
        result, _ = self.make("help")
        matrix = next(line for line in result.lines if line.startswith("  matrix "))
        self.assertIn("a prefix is used once", matrix)
        self.assertIn("never overwritten", matrix)

    def test_help_names_the_refusal_before_the_start_and_the_statuses_of_a_signal(self):
        # #98, AC12: what the recipe refuses before it starts a stack, with its status, and
        # the statuses a signal ends it with, as InterruptedMatrix shows them.
        result, _ = self.make("help")
        matrix = next(line for line in result.lines if line.startswith("  matrix "))
        self.assertRegex(
            matrix, r"a project that already has containers[^;]* is refused[^;]* with status 3"
        )
        # The image is built first (the `image` prerequisite): what is refused is the stack.
        self.assertIn(" is refused before a stack starts with status 3", matrix)
        self.assertNotIn("before anything starts", matrix)
        self.assertIn("make it-down IT_PROJECT=", matrix)
        for name, status in SIGNALS:
            with self.subTest(signal=name):
                self.assertRegex(matrix, rf"\bSIG{name}\b")
                self.assertRegex(matrix, rf"\b{status}\b")
        self.assertRegex(matrix, r"SIGHUP, SIGINT or SIGTERM [^;]*status 129, 130 or 143\b")


# A tool of the host that the recipe calls, played by a stand-in that first sends SIGTERM to
# the shell that runs the recipe, its parent: the signal arrives while that very step runs.
SIGNALLING_TOOL = """#!/bin/sh
kill -s TERM "$PPID"
{then}
"""
SIGNALS = (("HUP", 129), ("INT", 130), ("TERM", 143))


def default_signals():
    """A shell cannot trap a signal it was started ignoring: the three start at their default,
    whatever the process that runs these tests ignores."""
    for name in ("SIGHUP", "SIGINT", "SIGTERM"):
        signal.signal(getattr(signal, name), signal.SIG_DFL)


class InterruptedMatrix(MatrixStub):
    """A `make matrix` or `make cell` that a signal stops (ticket 4a.1, #98, AC2).

    The recipe ran no teardown: its stack stayed up, and a copy stopped in its turn left
    RUNS_OUT/<prefix>.lock, which failed every later copy under the prefix. Now SIGHUP, SIGINT
    and SIGTERM release the turn the recipe holds, remove its archive, take its stack down and
    end the recipe with 128 plus the signal's number. What no shell can catch (SIGKILL, a host
    that stops) still leaves both: the next run then names what is there and the command that
    removes it, and starts nothing on a stack it did not make."""

    def stopped(self, target="matrix", *variables, **env):
        """`make <target>` under the prefix p1, as `matrix`, with the signals at their default."""
        result = subprocess.run(
            [
                "make",
                "--no-print-directory",
                "-C",
                str(ROOT),
                target,
                "IT_ID=stub",
                "EOA_TAG=stub",
                f"RUNS_OUT={self.out}",
                "RUN_PREFIX=p1",
                *variables,
            ],
            capture_output=True,
            text=True,
            check=False,
            env={**self.env, "STUB_FAIL": "", **env},
            preexec_fn=default_signals,
        )
        result.lines = result.stdout.splitlines()
        calls = calls_of(self.log)
        return result, calls

    def tool(self, name, then):
        """Put a stand-in for the host's `name` first on PATH: SIGTERM to the recipe's shell,
        then `then`, where {real} is the host's own tool."""
        path = Path(self.tmp.name) / "bin" / name
        path.write_text(
            SIGNALLING_TOOL.replace("{then}", then.replace("{real}", shutil.which(name))),
            encoding="utf-8",
        )
        path.chmod(0o755)

    def test_the_archives_seen_are_those_of_this_tests_own_runs(self):
        # #98, AC10. `archives()` looked for `eoa-runs.*` in the host's directory of
        # temporary files, which every `make docker-test` on the host shares: the archive of
        # another run, there for the seconds of its copy, made the comparison of before and
        # after differ. Each test now gives its recipes a directory of temporary files of
        # their own, and looks there: an archive of another run is never seen, and the
        # recipe's own is where the test looks while the shard is copied.
        seen = Path(self.tmp.name) / "seen"
        with tempfile.NamedTemporaryFile(prefix="eoa-runs.", dir=tempfile.gettempdir()) as other:
            self.assertNotIn(Path(other.name), self.archives())
            result, _ = self.matrix("matrix", "", STUB_SEEN=str(seen))
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(self.archives(), set())
        self.assertRegex(seen.read_text(encoding="utf-8"), r"\Aeoa-runs\.\w{6}\n\Z")

    def test_a_signal_during_the_shard_takes_the_stack_down_and_leaves_nothing(self):
        for target in ("matrix", "cell"):
            for name, status in SIGNALS:
                with self.subTest(target=target, signal=name):
                    self.log.unlink(missing_ok=True)
                    before = self.archives()
                    result, calls = self.stopped(
                        target,
                        "CELL=sync/none/T4",
                        STUB_SIGNAL=name,
                        STUB_SIGNAL_AT="entrypoint.sh matrix",
                    )
                    self.assertEqual(self.recipe_status(result), [status], result.stderr)
                    self.assertIn(f"matrix: stopped by SIG{name}", result.stderr)
                    ran = next(index for index, call in enumerate(calls) if HARNESS in call)
                    self.assertTrue(any(DOWN in call for call in calls[ran + 1 :]), calls)
                    self.assertIn(MX_CLEAN, result.lines)
                    # Nothing ran after the signal but the teardown, and nothing is left.
                    self.assertFalse(any(ARCHIVE in call for call in calls), calls)
                    self.assertEqual(self.copied(), [])
                    self.assertEqual(self.archives(), before)

    def test_a_signal_while_the_stack_starts_takes_it_down(self):
        result, calls = self.stopped(STUB_SIGNAL="INT", STUB_SIGNAL_AT="up --detach")
        self.assertEqual(self.recipe_status(result), [130], result.stderr)
        self.assertFalse(any(" exec " in call for call in calls), calls)
        self.assertTrue(any(DOWN in call for call in calls), calls)
        self.assertIn(MX_CLEAN, result.lines)

    def test_a_signal_during_the_copy_releases_the_turn_this_copy_holds(self):
        # The first move of the copy is stopped: the turn, RUNS_OUT/p1.lock, is this
        # recipe's, and it is released. What was not moved yet stays whole in the shard's
        # own directory, which the message names; nothing is lost and nothing is half-moved.
        self.tool("mv", 'exec {real} "$@"')
        result, calls = self.stopped()
        self.assertEqual(self.recipe_status(result), [143], result.stderr)
        self.assertFalse((self.out / "p1.lock").exists(), self.copied())
        kept = self.unplaced()
        self.assertEqual(len(kept), 1, self.copied())
        self.assertIn(f"is kept in {kept[0]}", result.stderr)
        self.assertEqual(
            sorted(self.held(self.out / "p1") + self.held(kept[0])),
            ["p1-cells-1of1.csv", RUN_ID, f"{RUN_ID}/verdict.json"],
        )
        self.assertEqual(self.held(self.out / "p1"), ["p1-cells-1of1.csv"])
        self.assertTrue(any(DOWN in call for call in calls), calls)
        self.assertIn(MX_CLEAN, result.lines)
        # The next copy under the prefix, with the host's own `mv`, takes its turn at once.
        (Path(self.tmp.name) / "bin" / "mv").unlink()
        self.log.unlink()
        other, _ = self.matrix(
            "matrix",
            "",
            "SHARD=2/2",
            "COPY_TURN_WAIT=1",
            STUB_TAR=self.runner_of(
                "2of2",
                {
                    f"{OTHER_RUN_ID}/verdict.json": '{"duplicates": 0}\n',
                    "p1-cells-2of2.csv": "workload,durability\n",
                },
            ),
        )
        self.assertEqual(other.returncode, 0, other.stderr)
        self.assertTrue((self.out / "p1" / OTHER_RUN_ID / "verdict.json").is_file())

    def test_a_signal_while_waiting_never_releases_the_turn_of_another_copy(self):
        # Another copy under the prefix took the turn while this shard ran, and holds it;
        # this one is stopped while it waits.
        self.tool("sleep", "exit 0")
        result, calls = self.stopped(
            "matrix",
            "COPY_TURN_WAIT=5",
            STUB_TURN_AT="entrypoint.sh matrix",
            STUB_TURN=str(self.out / "p1.lock"),
        )
        self.assertEqual(self.recipe_status(result), [143], result.stderr)
        self.assertTrue((self.out / "p1.lock").is_dir())
        self.assertFalse((self.out / "p1").exists() and self.held(self.out / "p1"))
        kept = self.unplaced()
        self.assertEqual(len(kept), 1, self.copied())
        self.assertEqual(
            self.held(kept[0]), ["p1-cells-1of1.csv", RUN_ID, f"{RUN_ID}/verdict.json"]
        )
        self.assertTrue(any(DOWN in call for call in calls), calls)
        self.assertIn(MX_CLEAN, result.lines)

    def test_a_stack_that_cannot_be_taken_down_after_a_signal_is_named_with_its_command(self):
        result, _ = self.stopped(
            STUB_SIGNAL="TERM", STUB_SIGNAL_AT="entrypoint.sh matrix", STUB_FAIL="down --volumes"
        )
        self.assertEqual(self.recipe_status(result), [143], result.stderr)
        self.assertNotIn(MX_CLEAN, result.lines)
        self.assertIn("take it down with: make it-down IT_PROJECT=eoa-mx-stub-1of1", result.stderr)

    def test_the_run_after_a_killed_one_names_the_stack_it_left_and_starts_nothing(self):
        # SIGKILL runs no teardown: the containers of the shard's project are still there.
        # The next run of that shard starts nothing on them, runs no shard and takes
        # nothing down, since the stack may be a run's that is still going: it ends with 3
        # and the command that removes the stack.
        for target in ("matrix", "cell"):
            with self.subTest(target=target):
                self.log.unlink(missing_ok=True)
                result, calls = self.matrix(target, "", "CELL=sync/none/T4", STUB_LEFTOVER="c1\nc2")
                self.assertEqual(self.recipe_status(result), [3], result.stderr)
                self.assertEqual(calls[1:], [f"{LEFT}1of1"], calls)
                self.assertIn("matrix: eoa-mx-stub-1of1 has containers already", result.stderr)
                self.assertIn(
                    "take it down with: make it-down IT_PROJECT=eoa-mx-stub-1of1", result.stderr
                )
                self.assertEqual(self.copied(), [])

    def test_the_command_the_messages_name_takes_that_stack_down(self):
        result, calls = self.make("it-down", "", "IT_PROJECT=eoa-mx-stub-1of1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls[0], f"compose -p eoa-mx-stub-1of1 -f deploy/compose.yaml{DOWN}")
        self.assertIn(MX_CLEAN, result.lines)

    def test_a_turn_a_killed_run_left_is_found_before_the_shard_starts(self):
        # #98, AC9. SIGKILL in the copy leaves RUNS_OUT/<prefix>.lock. The next run under
        # the prefix met it only when it came to copy, after its whole shard had run, and
        # kept the runs in a directory no command places afterwards. Now the turn is looked
        # for before anything of the shard starts: one still there after COPY_TURN_WAIT
        # seconds ends the recipe with 3 and the `rmdir` that removes it, and no stack
        # starts, no run is made and nothing is left to place.
        turn = self.out / "p1.lock"
        turn.mkdir(parents=True)
        for target in ("matrix", "cell"):
            with self.subTest(target=target):
                self.log.unlink(missing_ok=True)
                result, calls = self.matrix(target, "", "CELL=sync/none/T4", "COPY_TURN_WAIT=1")
                self.assertEqual(self.recipe_status(result), [3], result.stderr)
                self.assertRegex(calls[0], BUILD)
                self.assertEqual(calls[1:], [])
                refusal = [
                    line for line in result.stderr.splitlines() if line.startswith("matrix: ")
                ]
                self.assertEqual(len(refusal), 1, result.stderr)
                self.assertIn(f"matrix: {turn} is there before shard 1/1 starts", refusal[0])
                self.assertIn("no stack is started", refusal[0])
                self.assertIn(f"remove it with: rmdir {turn}", refusal[0])
                self.assertTrue(turn.is_dir())
                self.assertEqual(self.copied(), ["p1.lock"])

    def test_a_turn_that_another_copy_gives_back_in_time_does_not_stop_the_shard(self):
        # The turn is also what a copy of another shard of the execution holds for the
        # milliseconds of its moves: the recipe waits for it, as its own copy does, and
        # goes on once it is free. Here the stand-in for `sleep` gives it back.
        turn = self.out / "p1.lock"
        turn.mkdir(parents=True)
        waiting = Path(self.tmp.name) / "bin" / "sleep"
        waiting.write_text(f'#!/bin/sh\nrmdir "{turn}"\n', encoding="utf-8")
        waiting.chmod(0o755)
        result, calls = self.matrix("matrix", "", "COPY_TURN_WAIT=5")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(any(HARNESS in call for call in calls), calls)
        self.assertEqual(
            self.copied(),
            ["p1", "p1/p1-cells-1of1.csv", f"p1/{RUN_ID}", f"p1/{RUN_ID}/verdict.json"],
        )

    def test_a_wait_that_is_not_a_whole_number_of_seconds_is_refused_before_any_wait(self):
        # #98, review of PR #134. Both waits for the turn end on `[ $waited -ge <wait> ]`:
        # with an empty COPY_TURN_WAIT or a word that is an error of `[`, which `if` reads
        # as false, so the wait went on for as long as the turn was there. Such a value is
        # now refused with status 2 before any wait, with or without a turn to wait for,
        # and nothing but the image is built. The stand-in for `sleep` notes its call and
        # gives the turn back, so a recipe that waits all the same ends, and fails here.
        turn = self.out / "p1.lock"
        slept = Path(self.tmp.name) / "slept"
        waiting = Path(self.tmp.name) / "bin" / "sleep"
        script = f'#!/bin/sh\necho slept >> "{slept}"\nrmdir "{turn}"\n'
        waiting.write_text(script, encoding="utf-8")
        waiting.chmod(0o755)
        for target in ("matrix", "cell"):
            for value in ("", "soon", "1.5", "-1", "3 0"):
                for left in (True, False):
                    with self.subTest(target=target, value=value, turn_left=left):
                        self.log.unlink(missing_ok=True)
                        shutil.rmtree(self.out, ignore_errors=True)
                        if left:
                            turn.mkdir(parents=True)
                        result, calls = self.matrix(
                            target, "", "CELL=sync/none/T4", f"COPY_TURN_WAIT={value}"
                        )
                        self.assertEqual(self.recipe_status(result), [2], result.stderr)
                        self.assertRegex(calls[0], BUILD)
                        self.assertEqual(calls[1:], [])
                        refusal = [
                            line
                            for line in result.stderr.splitlines()
                            if line.startswith("matrix: ")
                        ]
                        self.assertEqual(len(refusal), 1, result.stderr)
                        self.assertIn(f"COPY_TURN_WAIT='{value}'", refusal[0])
                        self.assertIn("not a whole number of seconds", refusal[0])
                        self.assertIn("no stack is started", refusal[0])
                        self.assertFalse(slept.exists(), "the recipe waited")
                        self.assertEqual(self.copied(), ["p1.lock"] if left else [])

    def test_a_wait_of_a_whole_number_of_seconds_is_taken_as_before(self):
        # Digits only is the whole rule: 0 and a number with a leading zero stay accepted.
        for value in ("0", "07"):
            with self.subTest(value=value):
                self.log.unlink(missing_ok=True)
                shutil.rmtree(self.out, ignore_errors=True)
                result, _ = self.matrix("matrix", "", f"COPY_TURN_WAIT={value}")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(f"p1/{RUN_ID}/verdict.json", self.copied())

    def test_a_project_with_a_network_or_a_volume_and_no_container_is_refused(self):
        # #98, AC8. The check before the start listed containers only. A killed run whose
        # containers were removed by hand, or a teardown that stopped midway, leaves the
        # project's network or its volumes, and the next stack started on them: on the
        # Postgres volume of the run before. Such a project is refused as one with
        # containers is: status 3, each thing that is left named, with the command that
        # removes it, and nothing is started or taken down.
        volume = "eoa-mx-stub-1of1_pgdata"
        for target in ("matrix", "cell"):
            for left, named in (
                ({"STUB_LEFT_NETWORKS": "n1"}, ("network n1",)),
                ({"STUB_LEFT_VOLUMES": volume}, (f"volume {volume}",)),
                (
                    {"STUB_LEFT_NETWORKS": "n1\nn2", "STUB_LEFT_VOLUMES": volume},
                    ("network n1", "network n2", f"volume {volume}"),
                ),
            ):
                with self.subTest(target=target, left=left):
                    self.log.unlink(missing_ok=True)
                    result, calls = self.matrix(target, "", "CELL=sync/none/T4", **left)
                    self.assertEqual(self.recipe_status(result), [3], result.stderr)
                    self.assertEqual(
                        calls[1:],
                        [f"{LEFT}1of1", f"{LEFT_NETWORKS}1of1", f"{LEFT_VOLUMES}1of1"],
                    )
                    refusal = [
                        line
                        for line in result.stderr.splitlines()
                        if line.startswith("matrix: eoa-mx-stub-1of1 has no container but")
                    ]
                    self.assertEqual(len(refusal), 1, result.stderr)
                    for name in named:
                        self.assertIn(name, refusal[0])
                    self.assertIn(
                        "remove them with: make it-down IT_PROJECT=eoa-mx-stub-1of1", refusal[0]
                    )
                    self.assertNotIn("has containers already", result.stderr)
                    self.assertEqual(self.copied(), [])

    def test_a_stack_whose_containers_networks_or_volumes_cannot_be_listed_is_not_started(self):
        for command in ("ps -a", "network ls", "volume ls"):
            with self.subTest(command=command):
                self.log.unlink(missing_ok=True)
                result, calls = self.matrix("matrix", command)
                self.assertEqual(self.recipe_status(result), [3], result.stderr)
                self.assertIn("could not be listed: no stack is started", result.stderr)
                self.assertFalse([call for call in calls if call.startswith("compose ")], calls)
                self.assertEqual(self.copied(), [])

    def test_a_run_that_no_signal_stops_is_as_before(self):
        result, _ = self.stopped()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("stopped by", result.stderr)
        self.assertEqual(
            self.copied(),
            ["p1", "p1/p1-cells-1of1.csv", f"p1/{RUN_ID}", f"p1/{RUN_ID}/verdict.json"],
        )


# `make bench` (ticket 4c.1, #16, AC1 and AC3): the benchmark of the fix's per-call overhead,
# in the runner of a stack of its own, by the rules of `make matrix`.
BENCH = " exec -T runner /app/docker/entrypoint.sh bench --prefix "
BENCH_ARCHIVE = " exec -T runner tar -C /tmp/eoa-harness/experiments/bench -cf - "
BENCH_COMPOSE = "compose -p eoa-bench-stub -f deploy/compose.yaml"
BENCH_LEFT = "-q --filter label=com.docker.compose.project=eoa-bench-stub"
BENCH_CLEAN = "it-down: no container, network or volume of eoa-bench-stub remains"
# What the benchmark leaves in the runner under its prefix (eoa.harness.bench.FILES).
BENCH_FILES = {
    "p1/versions.json": '{"arch": "aarch64"}\n',
    "p1/times.csv": "fix,arch,repetition,call,ms\nnone,aarch64,0,0,1.5\n",
    "p1/method.json": '{"percentile": "nearest-rank"}\n',
    "p1/bench.csv": "fix,arch,count,p50_ms,p99_ms\nnone,aarch64,1,1.5,1.5\n",
}
BENCH_COPIED = ["p1", "p1/bench.csv", "p1/method.json", "p1/times.csv", "p1/versions.json"]


class BenchTarget(MatrixStub):
    """`make bench` against the stub, which plays the runner a benchmark wrote its files in."""

    def setUp(self):
        super().setUp()
        self.out = Path(self.tmp.name) / "out" / "bench"
        self.env.update(STUB_TAR=self.runner_of("bench", BENCH_FILES))

    def archives(self):
        return set(self.temporary.glob("eoa-bench.*"))

    def bench(self, fail="", *variables, **env):
        prefix = (
            () if any(each.startswith("RUN_PREFIX=") for each in variables) else ("RUN_PREFIX=p1",)
        )
        return self.make("bench", fail, f"BENCH_OUT={self.out}", *prefix, *variables, **env)

    def stopped(self, **env):
        """`make bench` under the prefix p1 with the signals at their default."""
        result = subprocess.run(
            [
                "make",
                "--no-print-directory",
                "-C",
                str(ROOT),
                "bench",
                "IT_ID=stub",
                "EOA_TAG=stub",
                f"BENCH_OUT={self.out}",
                "RUN_PREFIX=p1",
            ],
            capture_output=True,
            text=True,
            check=False,
            env={**self.env, "STUB_FAIL": "", **env},
            preexec_fn=default_signals,
        )
        result.lines = result.stdout.splitlines()
        calls = calls_of(self.log)
        return result, calls

    def unplaced(self):
        return sorted(self.out.glob("p1.unplaced.*"))

    def test_bench_runs_the_benchmark_in_the_runner_of_a_stack_of_its_own(self):
        result, calls = self.bench()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertRegex(calls[0], BUILD)
        self.assertEqual(
            calls[1:],
            [
                f"ps -a {BENCH_LEFT}",
                f"network ls {BENCH_LEFT}",
                f"volume ls {BENCH_LEFT}",
                INSPECT,
                f"{BENCH_COMPOSE} up --detach --wait --wait-timeout 180",
                f"{BENCH_COMPOSE}{CONTAINERS}",
                RUNNING,
                # No count: the 5 repetitions of 200 calls are the benchmark's own defaults.
                f"{BENCH_COMPOSE}{BENCH}p1",
                f"{BENCH_COMPOSE}{BENCH_ARCHIVE}p1",
                f"{BENCH_COMPOSE}{DOWN}",
                f"ps -a {BENCH_LEFT}",
                f"network ls {BENCH_LEFT}",
                f"volume ls {BENCH_LEFT}",
            ],
        )
        self.assertIn(BENCH_CLEAN, result.lines)
        self.assertEqual(self.up_env.read_text(encoding="utf-8"), f"EOA_IMAGE_ID={IMAGE_ID}\n")

    def test_bench_copies_the_csv_the_raw_times_and_versions_json_to_the_host(self):
        result, _ = self.bench()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.copied(), BENCH_COPIED)
        for name, text in BENCH_FILES.items():
            with self.subTest(name=name):
                self.assertEqual(self.text(name), text)
        self.assertEqual(self.archives(), set())

    def test_bench_without_a_prefix_names_the_execution_after_the_utc_time(self):
        # The stub's runner holds p1 whatever it is asked for, so the copy finds no benchmark
        # under the prefix of the time: what is pinned here is the prefix the role is given.
        _, calls = self.bench("", "RUN_PREFIX=")
        run = [call for call in calls if BENCH in call]
        self.assertEqual(len(run), 1, calls)
        found = re.fullmatch(rf".*{BENCH}(\d{{8}}T\d{{6}}Z)", run[0])
        self.assertIsNotNone(found, run[0])
        archived = [call for call in calls if BENCH_ARCHIVE in call]
        self.assertEqual(archived, [f"{BENCH_COMPOSE}{BENCH_ARCHIVE}{found.group(1)}"])

    def test_a_prefix_is_used_once_and_refused_before_a_stack_starts(self):
        result, _ = self.bench()
        self.assertEqual(result.returncode, 0, result.stderr)
        before = {name: self.text(name) for name in BENCH_FILES}
        self.log.unlink()
        again, calls = self.bench(STUB_TAR=self.runner_of("other", {"p1/bench.csv": "other\n"}))
        self.assertEqual(self.recipe_status(again), [2], again.stderr)
        self.assertIn("a prefix is used once", again.stderr)
        self.assertIn("take another RUN_PREFIX", again.stderr)
        # The image was built (the prerequisite); no stack was asked for, started or run on.
        self.assertEqual(len(calls), 1, calls)
        self.assertEqual({name: self.text(name) for name in BENCH_FILES}, before)

    def test_a_prefix_taken_while_the_benchmark_ran_is_never_overwritten(self):
        taken = self.out / "p1"
        result, _ = self.bench(STUB_TURN_AT="entrypoint.sh bench", STUB_TURN=str(taken))
        self.assertEqual(self.recipe_status(result), [3], result.stderr)
        self.assertIn("is there already: it is not overwritten", result.stderr)
        self.assertEqual(list(taken.iterdir()), [])
        (kept,) = self.unplaced()
        self.assertIn(f"kept whole in {kept}", result.stderr)
        self.assertEqual(self.held(kept), BENCH_COPIED)
        self.assertIn(BENCH_CLEAN, result.lines)

    def test_a_benchmark_that_fails_fails_the_target_and_nothing_is_copied(self):
        # The stub's failing call ends with 1, as the benchmark does when a call fails: it
        # wrote no bench.csv, so there is nothing to copy that would look like a result.
        result, calls = self.bench("entrypoint.sh bench")
        self.assertEqual(self.recipe_status(result), [1], result.stderr)
        self.assertIn("bench: the benchmark ended with status 1", result.stderr)
        self.assertFalse(any(BENCH_ARCHIVE in call for call in calls), calls)
        self.assertEqual(self.copied(), [])
        self.assertTrue(any(DOWN in call for call in calls), calls)
        self.assertIn(BENCH_CLEAN, result.lines)
        self.assertEqual(self.archives(), set())

    def test_a_copy_without_its_csv_is_no_result(self):
        partial = {name: text for name, text in BENCH_FILES.items() if name != "p1/bench.csv"}
        for label, files in (("partial", partial), ("empty", {**partial, "p1/bench.csv": ""})):
            with self.subTest(copy=label):
                shutil.rmtree(self.out, ignore_errors=True)
                result, _ = self.bench(STUB_TAR=self.runner_of(label, files))
                self.assertEqual(self.recipe_status(result), [3], result.stderr)
                self.assertIn("holds no bench.csv", result.stderr)
                self.assertFalse((self.out / "p1").exists())
                self.assertEqual(len(self.unplaced()), 1)
                self.assertIn(BENCH_CLEAN, result.lines)

    def test_a_failing_copy_fails_the_target(self):
        result, _ = self.bench("tar -C")
        self.assertEqual(self.recipe_status(result), [3], result.stderr)
        self.assertIn("bench: the benchmark was not copied whole", result.stderr)
        self.assertEqual(self.copied(), [])
        self.assertIn(BENCH_CLEAN, result.lines)
        self.assertEqual(self.archives(), set())

    def test_the_stack_is_taken_down_when_it_does_not_start(self):
        result, calls = self.bench("up --detach")
        self.assertEqual(self.recipe_status(result), [3], result.stderr)
        self.assertFalse(any(" exec " in call for call in calls), calls)
        self.assertTrue(any(DOWN in call for call in calls), calls)
        self.assertIn(BENCH_CLEAN, result.lines)

    def test_a_stack_that_runs_another_image_runs_no_benchmark(self):
        other = "sha256:" + "0123456789abcdef" * 4
        result, calls = self.bench(STUB_RUNNING=f"{IMAGE_ID} {other}")
        self.assertEqual(self.recipe_status(result), [2], result.stderr)
        self.assertIn("does not run the image whose id its runner was given", result.stderr)
        self.assertFalse(any(" exec " in call for call in calls), calls)
        self.assertEqual(self.copied(), [])
        self.assertIn(BENCH_CLEAN, result.lines)

    def test_bench_fails_when_the_leftover_check_fails(self):
        result, calls = self.bench(STUB_FAIL_ONCE_DOWN="volume ls")
        self.assertEqual(self.recipe_status(result), [3], result.stderr)
        self.assertTrue(any(DOWN in call for call in calls), calls)
        self.assertNotIn(BENCH_CLEAN, result.lines)

    def test_a_project_that_has_containers_networks_or_volumes_already_is_refused(self):
        # As `make matrix` since PR #115: nothing is started on what a stopped run left,
        # and nothing is taken down, since it may be a benchmark that is still going.
        down = "make it-down IT_PROJECT=eoa-bench-stub"
        for left, named, asked in (
            ({"STUB_LEFTOVER": "c1\nc2"}, "has containers already", 1),
            ({"STUB_LEFT_NETWORKS": "n1"}, "network n1,", 3),
            ({"STUB_LEFT_VOLUMES": "eoa-bench-stub_pgdata"}, "volume eoa-bench-stub_pgdata,", 3),
        ):
            with self.subTest(left=left):
                self.log.unlink(missing_ok=True)
                result, calls = self.bench(**left)
                self.assertEqual(self.recipe_status(result), [3], result.stderr)
                self.assertEqual(len(calls), 1 + asked, calls)
                self.assertIn(named, result.stderr)
                self.assertIn(down, result.stderr)
                self.assertEqual(self.copied(), [])

    def test_a_project_that_cannot_be_listed_is_not_started(self):
        for command in ("ps -a", "network ls", "volume ls"):
            with self.subTest(command=command):
                self.log.unlink(missing_ok=True)
                result, calls = self.bench(command)
                self.assertEqual(self.recipe_status(result), [3], result.stderr)
                self.assertIn("could not be listed: no stack is started", result.stderr)
                self.assertFalse([call for call in calls if call.startswith("compose ")], calls)

    def test_the_command_the_messages_name_takes_that_stack_down(self):
        result, calls = self.make("it-down", "", "IT_PROJECT=eoa-bench-stub")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls[0], f"{BENCH_COMPOSE}{DOWN}")
        self.assertIn(BENCH_CLEAN, result.lines)

    def test_a_signal_during_the_benchmark_takes_the_stack_down_and_copies_nothing(self):
        for name, status in SIGNALS:
            with self.subTest(signal=name):
                self.log.unlink(missing_ok=True)
                result, calls = self.stopped(STUB_SIGNAL=name, STUB_SIGNAL_AT="entrypoint.sh bench")
                self.assertEqual(self.recipe_status(result), [status], result.stderr)
                self.assertIn(f"bench: stopped by SIG{name}", result.stderr)
                ran = next(index for index, call in enumerate(calls) if BENCH in call)
                self.assertTrue(any(DOWN in call for call in calls[ran + 1 :]), calls)
                self.assertFalse(any(BENCH_ARCHIVE in call for call in calls), calls)
                self.assertIn(BENCH_CLEAN, result.lines)
                self.assertEqual(self.copied(), [])
                self.assertEqual(self.archives(), set())

    def test_a_signal_while_the_stack_starts_takes_it_down(self):
        result, calls = self.stopped(STUB_SIGNAL="INT", STUB_SIGNAL_AT="up --detach")
        self.assertEqual(self.recipe_status(result), [130], result.stderr)
        self.assertFalse(any(" exec " in call for call in calls), calls)
        self.assertTrue(any(DOWN in call for call in calls), calls)
        self.assertIn(BENCH_CLEAN, result.lines)

    def test_a_stack_that_cannot_be_taken_down_after_a_signal_is_named_with_its_command(self):
        result, _ = self.stopped(
            STUB_SIGNAL="TERM", STUB_SIGNAL_AT="entrypoint.sh bench", STUB_FAIL="down --volumes"
        )
        self.assertEqual(self.recipe_status(result), [143], result.stderr)
        self.assertNotIn(BENCH_CLEAN, result.lines)
        self.assertIn("take it down with: make it-down IT_PROJECT=eoa-bench-stub", result.stderr)

    def test_a_run_that_no_signal_stops_is_as_before(self):
        result, _ = self.stopped()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("stopped by", result.stderr)
        self.assertEqual(self.copied(), BENCH_COPIED)

    def test_bench_runs_nothing_when_the_image_build_fails(self):
        result, calls = self.bench("build -f")
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertEqual(len(calls), 1, calls)

    def test_bench_mounts_nothing_and_adds_no_privilege(self):
        _, calls = self.bench()
        self.assertTrue(any(BENCH in call for call in calls), calls)
        for call in calls:
            self.assertNotRegex(
                call,
                r"(^| )(-v|--volume|--mount|--privileged|--cap-add|--security-opt"
                r"|--device|--pid|--userns|--network[ =]host)\b",
            )

    def test_help_names_bench_its_counts_its_output_and_its_statuses(self):
        result, _ = self.make("help")
        bench = next(line for line in result.lines if line.startswith("  bench "))
        for wanted in (
            "5 repetitions of 200 payments.charge calls",
            "none, client, server and both",
            "experiments/bench/<prefix>/",
            "bench.csv",
            "a prefix is used once",
            "is refused before a stack starts with status 3",
            "make it-down IT_PROJECT=",
            "status 129, 130 or 143",
        ):
            with self.subTest(wanted=wanted):
                self.assertIn(wanted, bench)


# The configured gates (ticket 2b.1, ADR 0010; ticket 2b.2 points .agents/config.json at them).
# AGENT_POLICY_TESTS_RAN=1 skips the policy suite of `make test` here: test_make.py shows that
# gate-test runs it, and its own run takes minutes.
SKIP_POLICY = "AGENT_POLICY_TESTS_RAN=1"
NATIVE_JOB = "eoa CI job native"


# On a host the gates run a role as RUN steps of its gate stage of docker/Dockerfile, built with
# a cache-only output, so a gate run creates no image, tagged or untagged: agents may be denied
# `docker image rm`, so nothing could remove one (ADR 0010, ADR 0003). The stage is never cached,
# so every run prints the role's results, and a failing role fails the build.
GATE_BUILD = (
    "buildx build -f docker/Dockerfile --progress=plain --output type=cacheonly "
    "--no-cache-filter gate-{role} --target gate-{role} ."
)
# Every docker option that would create, load or push an image, or tag one.
IMAGE_OUTPUT = r"(^| )(-t|--tag|--load|--push|-o|--output(?! type=cacheonly( |$)))( |=|$)"


class GateTargetsOnAHost(StubDocker):
    """Without GITHUB_ACTIONS: the project's checks run in the gate stages of eoa-app's
    Dockerfile, built from the tree with no image output."""

    def assert_one_gate_build(self, calls, role):
        self.assertEqual(calls, [BUILDX_CHECK, GATE_BUILD.format(role=role)])
        for call in calls:
            self.assertNotRegex(call, IMAGE_OUTPUT)
            self.assertFalse(call.startswith(("run ", "build ", "create ", "image ")), call)

    def test_gate_lint_runs_the_template_lint_then_the_check_stage_with_no_image(self):
        result, calls = self.make("gate-lint")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("./scripts/sync-claude-skills.sh --check", result.stdout)
        self.assert_one_gate_build(calls, "check")

    def test_gate_lint_fails_when_the_check_stage_fails(self):
        result, calls = self.make("gate-lint", "--target gate-check")
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertEqual(calls[-1], GATE_BUILD.format(role="check"))

    def test_a_gate_without_buildx_fails_with_a_clear_message_and_builds_nothing(self):
        # Ticket 4a.5 (#88), AC2: the legacy builder knows neither the cache-only output nor
        # `RUN --network=none`, and its own failure does not say so.
        for target in ("gate-check", "gate-unit", "gate-lint", "gate-test", "coverage"):
            with self.subTest(target=target):
                self.log.unlink(missing_ok=True)
                result, calls = self.make(target, BUILDX_CHECK, SKIP_POLICY)
                self.assertNotEqual(result.returncode, 0, result.stdout)
                self.assertEqual(calls, [BUILDX_CHECK])
                self.assertRegex(
                    result.stderr, r"(?m)^gate-(check|unit): [^\n]*BuildKit[^\n]*buildx"
                )
                self.assertIn("docs/testing.md", result.stderr)

    def test_the_testing_guide_states_the_buildkit_need_the_message_points_to(self):
        guide = (ROOT / "docs" / "testing.md").read_text(encoding="utf-8")
        stated = [line for line in guide.splitlines() if "BuildKit" in line]
        self.assertEqual(len(stated), 1, stated)
        for words in ("host gates", "`docker buildx version`", "GB10", "buildx v", "BuildKit v"):
            with self.subTest(words=words):
                self.assertIn(words, stated[0])

    def test_gate_test_runs_the_unit_stage_with_no_image(self):
        result, calls = self.make("gate-test", "", SKIP_POLICY)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Policy tests skipped", result.stdout)
        self.assert_one_gate_build(calls, "unit")

    def test_gate_test_fails_when_the_unit_stage_fails(self):
        result, calls = self.make("gate-test", "--target gate-unit", SKIP_POLICY)
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertEqual(calls[-1], GATE_BUILD.format(role="unit"))

    def test_coverage_checks_the_threshold_then_runs_the_unit_stage_with_no_image(self):
        result, calls = self.make("coverage")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("fail_under 85 is coverage_threshold 85", result.stdout)
        self.assert_one_gate_build(calls, "unit")

    def test_coverage_fails_when_the_unit_stage_fails(self):
        result, _calls = self.make("coverage", "--target gate-unit")
        self.assertNotEqual(result.returncode, 0, result.stdout)

    def test_the_image_output_pattern_catches_every_image_output(self):
        # The guard of assert_one_gate_build, checked against the forms it must refuse.
        for call in (
            "build -f docker/Dockerfile -t eoa-app:stub .",
            "buildx build --tag eoa-app:stub .",
            "buildx build --load .",
            "buildx build --push .",
            "buildx build -o type=docker .",
            "buildx build --output type=image .",
            "buildx build --output=type=docker .",
        ):
            with self.subTest(call=call):
                self.assertRegex(call, IMAGE_OUTPUT)
        self.assertNotRegex(GATE_BUILD.format(role="unit"), IMAGE_OUTPUT)

    def test_gates_name_no_place_they_do_not_run(self):
        for target in ("gate-lint", "gate-test", "coverage"):
            with self.subTest(target=target):
                result, _ = self.make(target, "", SKIP_POLICY)
                self.assertNotIn(NATIVE_JOB, result.stdout + result.stderr)


class GateTargetsInGitHubActions(StubDocker):
    """With GITHUB_ACTIONS=true (the template's Quality Gate, no Docker): what can run runs,
    and the rest names the eoa CI job that enforces it, never a silent skip."""

    def test_gates_build_no_image_and_name_the_native_job_and_its_role(self):
        for target, role in (("gate-lint", "check"), ("gate-test", "unit"), ("coverage", "unit")):
            with self.subTest(target=target):
                self.log.unlink(missing_ok=True)
                result, calls = self.make(target, "", SKIP_POLICY, GITHUB_ACTIONS="true")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(calls, [])
                self.assertRegex(
                    result.stdout, rf"(?m)^::notice[^\n]*{NATIVE_JOB}[^\n]*entrypoint\.sh {role}\b"
                )

    def test_gate_lint_still_runs_the_template_lint(self):
        result, _ = self.make("gate-lint", "", GITHUB_ACTIONS="true")
        self.assertIn("./scripts/sync-claude-skills.sh --check", result.stdout)

    def test_coverage_still_checks_the_threshold(self):
        result, _ = self.make("coverage", "", GITHUB_ACTIONS="true")
        self.assertIn("fail_under 85 is coverage_threshold 85", result.stdout)


class CoverageThreshold(StubDocker):
    """`make coverage` fails when pyproject.toml's fail_under is not coverage_threshold."""

    def tree(self, fail_under, threshold):
        root = Path(self.tmp.name) / "tree"
        (root / ".agents").mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / "Makefile", root / "Makefile")
        (root / ".agents" / "config.json").write_text(
            json.dumps({"coverage_threshold": threshold}), encoding="utf-8"
        )
        (root / "pyproject.toml").write_text(
            f"[tool.coverage.report]\nfail_under = {fail_under}\n", encoding="utf-8"
        )
        return root

    def test_coverage_fails_on_a_threshold_mismatch_and_runs_nothing(self):
        for actions in ("", "true"):
            with self.subTest(GITHUB_ACTIONS=actions):
                self.log.unlink(missing_ok=True)
                result, calls = self.make(
                    "coverage", "", root=self.tree(80, 85), GITHUB_ACTIONS=actions
                )
                self.assertNotEqual(result.returncode, 0, result.stdout)
                self.assertIn("coverage_threshold 85", result.stdout + result.stderr)
                self.assertEqual(calls, [])

    def test_the_threshold_check_passes_when_they_match(self):
        result, _ = self.make("coverage-threshold", "", root=self.tree(90, 90))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


class HelpNamesTheGates(StubDocker):
    def test_help_names_the_gate_targets(self):
        result, _ = self.make("help")
        for target in ("gate-lint", "gate-test", "coverage"):
            with self.subTest(target=target):
                self.assertRegex(result.stdout, rf"\n  {target} +\S")

    def test_help_of_check_names_the_paths_its_role_runs_on(self):
        # The entrypoint's `check` role and pyproject.toml's mypy files are the source: the
        # help line follows them (ticket 4a.4 added docker/ to both, #87).
        entrypoint = (ROOT / "docker" / "entrypoint.sh").read_text(encoding="utf-8")
        ruff = re.search(r"python -m ruff check --no-cache ([^|\n]+) \|\|", entrypoint)
        self.assertIsNotNone(ruff, "the check role's ruff line is not found")
        pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        result, _ = self.make("help")
        line = [line for line in result.lines if line.startswith("  check ")]
        self.assertEqual(len(line), 1, line)
        self.assertIn(f"ruff on {listing(ruff.group(1).split())} and mypy on ", line[0])
        self.assertIn(f"mypy on {listing(pyproject['tool']['mypy']['files'])} ", line[0])


def listing(names):
    """`a, b and c`."""
    return f"{', '.join(names[:-1])} and {names[-1]}"


if __name__ == "__main__":
    unittest.main()
