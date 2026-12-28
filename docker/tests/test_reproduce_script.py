"""The grader's script, scripts/reproduce.sh, against a stand-in `docker` (ticket 6.2, #216).

The stand-in keeps a small state (the image, the stack, the container of the files), notes each
call, and carries out for real what the script asks of tar, so the tests show what the script
asks of Docker, what it does when an answer is missing, and what is left behind. No container is
started. tests/integration/test_reproduce.py runs the script's Python and its runs for real.

Run: make docker-test
"""

from __future__ import annotations

import csv
import itertools
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "reproduce.sh"
GUIDE = ROOT / "docs" / "REPRODUCE.md"
COMMIT = "0123456789abcdef0123456789abcdef01234567"
IMAGE = "eoa-app:0123456789ab"
IMAGE_ID = "sha256:" + "a" * 64
RELEASED = "ghcr.io/ntsrigaud/eoa-app@sha256:" + "b" * 64
INFO = "28.1.1|8|16000000000|aarch64|linux|{root}|[name=seccomp,profile=builtin]"
NOT_FOUND = "E: Version '17.12-1.pgdg13+1' for 'postgresql-17' was not found"
ARCHIVE = (
    "--build-arg PGDG_URI=https://apt-archive.postgresql.org/pub/repos/apt"
    " --build-arg PGDG_SUITE=trixie-pgdg-archive"
)
COMPOSE = "compose -p eoa-grader -f deploy/compose.yaml"

STUB = r"""
import io, json, os, subprocess, sys, tarfile, time
from pathlib import Path

args = sys.argv[1:]
line = " ".join(args)
state = Path(os.environ["STUB_STATE"])
# The help starts nothing, and is not noted: a noted `up` is a stack that was started.
if line == "compose up --help":
    print("Usage:  docker compose up [OPTIONS] [SERVICE...]")
    print(os.environ.get("STUB_UP_HELP", "      --wait-timeout int   Maximum duration in seconds"))
    raise SystemExit(0)
with (state / "calls").open("a") as log:
    log.write(json.dumps(args) + "\n")
image, stack, released = state / "image", state / "stack", state / "released"
containers = {"eoa-grader-files": state / "files", "eoa-grader-lock": state / "lock"}
LOCK_ID = "1" * 64

def ref(name):
    return released if "@sha256:" in name else image

fail = os.environ.get("STUB_FAIL")
if fail and fail in line:
    print(os.environ.get("STUB_SAYS", "stub: " + line + " fails"), file=sys.stderr)
    # A build that fails once: the second one, from the archive, is another line.
    raise SystemExit(int(os.environ.get("STUB_STATUS", "1")))

HEADER = "effect_id,tool,args_hash,idempotency_key,run_id,committed_at\n"

def matrix(rest):
    where = Path(rest[rest.index("--root") + 1]).name
    prefix = rest[rest.index("--prefix") + 1]
    fix = where if where in ("none", "both") else "none"
    run = state / "runs" / where / (prefix + "-w1-sync-" + fix + "-T4-s000")
    run.mkdir(parents=True)
    key = "k1" if fix == "both" else ""
    tools = ["payments.charge"] * int(os.environ.get("STUB_CHARGES_" + fix, 1 + (fix == "none")))
    rows = [f"id-{n},{tool},h,{key},r,t\n" for n, tool in enumerate([*tools, "email.send"], 1)]
    (run / "ledger.csv").write_text(HEADER + "".join(rows))
    restarts = int(os.environ.get("STUB_RESTARTS", 1))
    (run / "verdict.json").write_text(json.dumps({"restarts": restarts, "x": 0}, indent=2))
    say("harness: a run")

def say(text):
    # As Docker's client does it: when nobody reads what a container writes, it ends with 1.
    try:
        print(text, flush=True)
    except BrokenPipeError:
        if os.environ.get("STUB_CUT") == "files stay" and args[0] == "run":
            containers["eoa-grader-files"].touch()
        os._exit(1)

def compose(rest):
    if rest == ["version", "--short"]:
        version = os.environ.get("STUB_COMPOSE", "2.35.1")
        print(version)
        raise SystemExit(0 if version else 1)
    rest = rest[4:]
    if rest[0] == "up":
        names = ("EOA_GIT_SHA", "EOA_IMAGE_ID", "EOA_TAG")
        stack.write_text(json.dumps([os.environ.get(name) for name in names]))
        (state / "up").write_text(stack.read_text())
        if os.environ.get("STUB_HANG"):
            time.sleep(1)
    elif rest[0] == "down":
        # As Compose does it: it says what it stops before it does, and a closed pipe ends it.
        print(" Container eoa-grader-runner-1  Stopping", file=sys.stderr, flush=True)
        stack.unlink(missing_ok=True)
        if (state / "runs").exists():
            import shutil
            shutil.rmtree(state / "runs")
    elif rest[3] == "tar":
        where = Path(rest[5]).parents[1].name
        out = io.BytesIO()
        with tarfile.open(fileobj=out, mode="w") as tar:
            tar.add(state / "runs" / where, arcname=".")
        sys.stdout.buffer.write(out.getvalue())
    else:
        matrix(rest)
        ended = ["sh", "-c", "exit " + os.environ.get("STUB_MATRIX", "0")]
        # What the script puts around the harness in the container is run for real.
        around = rest[3:7] if rest[3] == "sh" else []
        raise SystemExit(subprocess.run([*around, *ended]).returncode)

def run(rest):
    command = rest[rest.index("runner") + 1:]
    mounts = [rest[n + 1] for n, each in enumerate(rest) if each == "-v"]
    host = mounts[0].rsplit(":", 2)[0] if mounts else None
    if "eoa.checker" in command:
        Path(command[-1].replace("/out", host, 1)).write_text("cells\n")
    elif "eoa.checker.frozen" in command:
        (state / "archive").write_bytes(sys.stdin.buffer.read())
        say("frozen: " + " ".join(command[command.index("eoa.checker.frozen") + 1:]))
        raise SystemExit(int(os.environ.get("STUB_FROZEN", "0")))
    elif "eoa.harness" in command:
        cell = command[-1]
        raise SystemExit(int(os.environ.get("STUB_LIST", 0 if cell.count("/") == 2 else 2)))
    else:
        mapped = [each.replace("/out/", host + "/", 1) for each in command]
        raise SystemExit(subprocess.run(mapped).returncode)

first = args[0]
if first == "info":
    if "STUB_DENIED" in os.environ:
        print(os.environ["STUB_DENIED"], file=sys.stderr)
        print("||||||")
        raise SystemExit(1)
    print(os.environ["STUB_INFO"])
elif first == "compose":
    compose(args[1:])
elif first == "run":
    run(args[1:])
elif first == "image" and args[1] == "inspect":
    if not ref(args[-1]).exists():
        raise SystemExit(1)
    print("sha256:" + "a" * 64, os.environ.get("STUB_ARCH", "arm64"))
elif first == "load":
    loaded = os.environ.get("STUB_LOADS", "eoa-app:0123456789ab")
    if loaded == "eoa-app:0123456789ab":
        image.touch()
    print("Loaded image: " + loaded)
elif first == "pull":
    released.touch()
elif first in ("build", "tag"):
    image.touch()
elif line.startswith("image rm"):
    ref(args[-1]).unlink()
elif first == "create":
    # As Docker does it: of two that ask for one name at the same moment, one gets it.
    try:
        containers[args[args.index("--name") + 1]].touch(exist_ok=False)
    except FileExistsError:
        print("Conflict. The container name is already in use", file=sys.stderr)
        raise SystemExit(1)
    print(LOCK_ID)
elif first == "rm":
    containers["eoa-grader-lock" if args[-1] == LOCK_ID else args[-1]].unlink()
elif first == "ps" and "name=" in line:
    for name, there in containers.items():
        if f"name=^/{name}$" in args and there.exists():
            print(name)
elif first == "ps" and stack.exists():
    print("eoa-grader-runner-1")
elif line.startswith("network ls") and stack.exists():
    print("eoa-grader_stack")
"""


class Script(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.state = self.tmp / "state"
        self.here = self.tmp / "the caller"
        self.tree = self.tmp / "a tree"
        self.temporary = self.tmp / "tmp"
        for each in (self.state, self.here, self.temporary, self.tree / "scripts"):
            each.mkdir(parents=True)
        shutil.copy(SCRIPT, self.tree / "scripts")
        shutil.copytree(ROOT / "experiments" / "results", self.tree / "experiments" / "results")
        self.commit_file = self.tree / "COMMIT"
        self.commit_file.write_text(COMMIT + "\n", encoding="utf-8")
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        docker = self.bin / "docker"
        docker.write_text(f"#!{sys.executable}\n{STUB}", encoding="utf-8")
        docker.chmod(0o755)
        self.env = {
            "PATH": f"{self.bin}{os.pathsep}{os.environ['PATH']}",
            "HOME": str(self.tmp),
            "TMPDIR": str(self.temporary),
            "STUB_STATE": str(self.state),
            "STUB_INFO": INFO.format(root=self.tmp),
        }

    def has_image(self) -> None:
        (self.state / "image").touch()

    def script(self, *args: str, **env: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["sh", str(self.tree / "scripts" / "reproduce.sh"), *args],
            cwd=self.here,
            env=self.env | env,
            capture_output=True,
            text=True,
            check=False,
            stdin=subprocess.DEVNULL,
        )

    def calls(self) -> list[str]:
        path = self.state / "calls"
        lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
        return [" ".join(json.loads(line)) for line in lines]

    def refuses(self, tool: str, ending: str) -> None:
        """Make `tool` fail on a path with this ending, as on a file the caller may not read."""
        stand_in = self.bin / tool
        stand_in.write_text(
            f'#!/bin/sh\ncase "$*" in *{ending}) echo "{tool}: Permission denied" >&2; exit 1 ;;'
            f' esac\nexec {shutil.which(tool)} "$@"\n',
            encoding="utf-8",
        )
        stand_in.chmod(0o755)

    def nothing_left(self) -> None:
        self.assertFalse((self.state / "stack").exists(), "the stack is still there")
        self.assertFalse((self.state / "lock").exists(), "the lock is still there")
        self.assertFalse((self.state / "files").exists(), "the files container is still there")
        self.assertEqual(list(self.temporary.iterdir()), [], "a temporary file is still there")

    def assert_fails(self, result: subprocess.CompletedProcess[str], words: str) -> None:
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn(words, result.stderr)


class TheCommandLine(Script):
    def test_help_lists_every_command_and_needs_no_docker(self) -> None:
        result = self.script("help")
        self.assertEqual(result.returncode, 0, result.stderr)
        listed = re.findall(r"^  (\w+) ", result.stdout, flags=re.MULTILINE)
        self.assertEqual(
            listed, ["check", "load", "build", "demo", "smoke", "cell", "full", "verify", "clean"]
        )
        self.assertEqual(self.calls(), [])

    def test_a_wrong_command_line_is_refused_with_the_usage(self) -> None:
        for args in ((), ("app",), ("demo", "x"), ("cell",), ("cell", "a", "b"), ("clean", "x")):
            with self.subTest(args):
                result = self.script(*args)
                self.assert_fails(result, "usage: sh scripts/reproduce.sh <command>")
        self.assertEqual(self.calls(), [])

    def test_the_script_is_executable_and_no_bash_is_asked_for(self) -> None:
        self.assertTrue(os.access(SCRIPT, os.X_OK))
        self.assertTrue(SCRIPT.read_text(encoding="utf-8").startswith("#!/bin/sh\n"))


class Check(Script):
    def test_a_machine_with_everything_passes(self) -> None:
        result = self.script("check")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(
            result.stdout.splitlines(),
            [
                "ok       docker: Docker Engine 28.1.1 answers",
                "ok       compose: Docker Compose 2.35.1",
                "ok       machine: arm64, 8 CPUs, 16000 MB of memory",
                f"ok       disk: 10 GB or more are free at {self.tmp}",
                f"ok       commit: {COMMIT}, from the file COMMIT",
                f"next     image: {IMAGE} is not here yet: run `load`, or `build`",
                "check: this machine can run the experiment",
            ],
        )
        self.has_image()
        self.assertIn(f"ok       image: {IMAGE} is here", self.script("check").stdout)
        self.nothing_left()

    def test_each_thing_that_is_missing_is_named_with_what_to_do(self) -> None:
        info = self.env["STUB_INFO"]
        denied = "permission denied while trying to connect to the Docker daemon socket"
        for env, words in (
            ({"STUB_DENIED": denied}, 'sudo usermod -aG docker "$USER"'),
            ({"STUB_DENIED": "Cannot connect to the Docker daemon"}, "sudo systemctl start docker"),
            ({"STUB_INFO": info.replace("28.1.1", "20.10.7")}, "20.10.7 is too old: 24 or later"),
            ({"STUB_INFO": info.replace("seccomp", "userns")}, "userns-remap, which is not"),
            ({"STUB_COMPOSE": ""}, "docker-compose-v2 (Ubuntu's Docker) or docker-compose-plugin"),
            ({"STUB_COMPOSE": "1.29.2"}, "`docker compose` (version 2) is not there"),
            (
                {"STUB_COMPOSE": "2.3.3", "STUB_UP_HELP": "      --wait   Wait for services"},
                "Docker Compose 2.3.3 is too old: its `up` has no --wait-timeout. Update the"
                " package docker-compose-v2",
            ),
            ({"STUB_INFO": info.replace("aarch64", "riscv64")}, "linux on riscv64 is not"),
            ({"STUB_INFO": info.replace("|linux|", "|windows|")}, "windows on aarch64 is not"),
            ({"STUB_INFO": info.replace("|8|", "|1|")}, "Docker has 1 CPU: 2 are needed"),
            ({"STUB_INFO": info.replace("|16000", "|2000")}, "2000 MB of memory: a machine"),
        ):
            with self.subTest(words):
                result = self.script("check", **env)
                self.assertEqual(result.returncode, 2, result.stdout)
                missing = [x for x in result.stdout.splitlines() if x.startswith("missing ")]
                self.assertEqual(len(missing), 1, result.stdout)
                self.assertIn(words, missing[0])
                self.assertIn("check: 1 of the above missing", result.stdout)
        self.nothing_left()

    def test_too_little_disk_is_named(self) -> None:
        df = self.bin / "df"
        df.write_text("#!/bin/sh\necho header\necho /dev/x 9 9 3000000 9% /\n", encoding="utf-8")
        df.chmod(0o755)
        result = self.script("check")
        self.assertEqual(result.returncode, 2)
        self.assertIn(f"3 GB are free at {self.tmp}: 10 GB are needed", result.stdout)

    def test_without_docker_the_page_to_install_it_is_named(self) -> None:
        (self.bin / "docker").unlink()
        # A PATH of the tools the script uses and nothing else, whatever this machine has.
        for name in ("sh", "dirname", "mktemp", "rm", "cat", "grep", "df", "tar", "id"):
            (self.bin / name).symlink_to(str(shutil.which(name)))
        self.env["PATH"] = str(self.bin)
        result = self.script("check")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("there is no `docker` command", result.stdout)
        self.assertIn("https://docs.docker.com/engine/install/", result.stdout)
        # The rest is still said, and python3, git and jq were not missed.
        self.assertIn(f"ok       commit: {COMMIT}", result.stdout)
        self.assertEqual(result.stderr, "")


class TheCommit(Script):
    def git(self, *args: str) -> str:
        settings = ("user.name=t", "user.email=t@example.test", "commit.gpgsign=false")
        options = [word for setting in settings for word in ("-c", setting)]
        command = ["git", "-C", str(self.tree), *options, *args]
        done = subprocess.run(command, capture_output=True, text=True, check=True)
        return done.stdout.strip()

    def checkout(self) -> str:
        self.git("init", "-q")
        self.git("commit", "-q", "--allow-empty", "-m", "one")
        return self.git("rev-parse", "HEAD")

    def test_a_checkout_without_the_file_gives_the_commit_of_git(self) -> None:
        head = self.checkout()
        self.commit_file.unlink()
        self.assertIn(f"commit: {head}, from Git", self.script("check").stdout)

    def test_the_file_and_git_must_agree(self) -> None:
        head = self.checkout()
        self.assertIn(f"names {COMMIT}, and Git {head}", self.script("check").stdout)
        self.commit_file.write_text(head, encoding="utf-8")
        self.assertIn(f"commit: {head}, from the file COMMIT", self.script("check").stdout)

    def test_a_commit_that_is_not_known_is_never_guessed(self) -> None:
        self.has_image()
        for text in (None, "", "main", COMMIT[:12], COMMIT.upper(), f"{COMMIT}\n{COMMIT}"):
            with self.subTest(text):
                self.commit_file.unlink(missing_ok=True)
                if text is not None:
                    self.commit_file.write_text(text, encoding="utf-8")
                result = self.script("demo", EOA_GIT_SHA=COMMIT, GIT_DIR=str(ROOT / ".git"))
                self.assert_fails(result, "commit")
                self.assertFalse([call for call in self.calls() if " up " in call])

    def test_a_file_that_cannot_be_read_is_named_and_is_no_difference(self) -> None:
        self.has_image()
        self.refuses("cat", "/COMMIT")
        words = f"the file {self.commit_file} cannot be read"
        self.assert_fails(self.script("verify"), words)
        result = self.script("check")
        self.assertEqual(result.returncode, 2, result.stdout)
        self.assertIn(f"missing  commit: {words}", result.stdout)

    def test_a_tree_inside_another_repository_does_not_take_its_commit(self) -> None:
        subprocess.run(["git", "init", "-q", str(self.tmp)], check=True, capture_output=True)
        self.commit_file.unlink()
        result = self.script("check")
        self.assertIn("missing  commit: the commit of this copy is not known", result.stdout)


class TheImage(Script):
    def archive(self, path: Path) -> None:
        path.parent.mkdir()
        path.touch()

    def test_load_takes_the_archive_of_this_architecture(self) -> None:
        for named in ("images", "../images"):
            with self.subTest(named):
                place = (self.tree / named).resolve()
                self.archive(place / "eoa-app-arm64.tar.gz")
                result = self.script("load")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(
                    f"load --input {self.tree}/{named}/eoa-app-arm64.tar.gz", self.calls()
                )
                self.assertIn(f"load: {IMAGE} is here", result.stdout)
                shutil.rmtree(place)
        self.nothing_left()

    def test_an_archive_of_another_commit_is_refused(self) -> None:
        self.archive(self.tree / "images" / "eoa-app-arm64.tar.gz")
        other = "eoa-app:ffffffffffff"
        result = self.script("load", STUB_LOADS=other)
        self.assert_fails(result, f"holds {other}, not {IMAGE}, the image of this tree")
        self.assertIn(f"docker image rm {other}", result.stderr)
        self.assertNotIn("from before", result.stderr)
        # The image of this commit was there already: it is not said to come from the archive.
        self.has_image()
        result = self.script("load", STUB_LOADS=other)
        self.assert_fails(result, f"{IMAGE} is here from before, and is the one that is used")
        self.assertNotIn("load: ", result.stdout)

    def test_load_pulls_the_released_image_by_its_digest_alone(self) -> None:
        (self.tree / "IMAGE").write_text(RELEASED + "\n", encoding="utf-8")
        result = self.script("load")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"pull {RELEASED}", self.calls())
        self.assertIn(f"tag {RELEASED} {IMAGE}", self.calls())
        digest = "@sha256:" + "b" * 64
        for bad in ("ghcr.io/ntsrigaud/eoa-app:v0.3.0", f"--all-tags{digest}", "x@sha256:1"):
            with self.subTest(bad):
                (self.tree / "IMAGE").write_text(bad, encoding="utf-8")
                self.assert_fails(self.script("load"), "by its digest")
                self.assertFalse([call for call in self.calls() if bad in call])

    def test_a_file_image_that_cannot_be_read_is_named_and_is_no_difference(self) -> None:
        (self.tree / "IMAGE").write_text(RELEASED + "\n", encoding="utf-8")
        self.refuses("cat", "/IMAGE")
        for args in (("load",), ("clean", "--images")):
            with self.subTest(args):
                self.assert_fails(self.script(*args), f"the file {self.tree}/IMAGE cannot be read")

    def test_with_nothing_to_load_build_is_named(self) -> None:
        self.assert_fails(self.script("load"), "run `build`")

    def test_build_makes_the_image_of_this_tree(self) -> None:
        result = self.script("build")
        self.assertEqual(result.returncode, 0, result.stderr)
        builds = [call for call in self.calls() if call.startswith("build ")]
        self.assertEqual(builds, [f"build --progress plain -f docker/Dockerfile -t {IMAGE} ."])

    def test_a_postgres_that_left_the_main_repository_is_taken_from_the_archive(self) -> None:
        result = self.script("build", STUB_FAIL=f"{IMAGE} .", STUB_SAYS=NOT_FOUND)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        builds = [call for call in self.calls() if call.startswith("build ")]
        self.assertEqual(len(builds), 2, builds)
        self.assertEqual(
            builds[1], f"build --progress plain -f docker/Dockerfile -t {IMAGE} {ARCHIVE} ."
        )
        self.assertIn("building again from its archive", result.stdout)

    def test_no_other_failure_of_the_build_is_tried_again(self) -> None:
        for says in ("no route to host", NOT_FOUND.replace("postgresql-17", "curl")):
            with self.subTest(says):
                (self.state / "calls").unlink(missing_ok=True)
                result = self.script("build", STUB_FAIL="build --progress", STUB_SAYS=says)
                self.assert_fails(result, "the image was not built")
                builds = [call for call in self.calls() if call.startswith("build ")]
                self.assertEqual(len(builds), 1, builds)
                self.assertIn(says, result.stdout)

    def test_build_without_buildx_names_its_package(self) -> None:
        self.assert_fails(self.script("build", STUB_FAIL="buildx version"), "docker-buildx-plugin")

    def test_without_the_image_no_command_starts_anything(self) -> None:
        for args in (("demo",), ("smoke",), ("cell", "sync/none/T4"), ("full",), ("verify",)):
            with self.subTest(args):
                self.assert_fails(self.script(*args), f"the image {IMAGE} is not here: run `load`")
        self.has_image()
        self.assert_fails(self.script("demo", STUB_ARCH="amd64"), "is for amd64")
        self.assertFalse([call for call in self.calls() if " up " in call or call[:4] == "run "])


class TheRuns(Script):
    def setUp(self) -> None:
        super().setUp()
        self.has_image()

    def test_demo_shows_two_charges_without_the_fix_and_one_with_it(self) -> None:
        result = self.script("demo")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        rows = [line.split() for line in result.stdout.splitlines() if " row id-" in line]
        self.assertEqual(
            [(row[0], " ".join(row[3:])) for row in rows],
            [
                ("payments.charge", "no key"),
                ("payments.charge", "no key"),
                ("email.send", "no key"),
                ("payments.charge", "with a key"),
                ("email.send", "with a key"),
            ],
        )
        last = result.stdout.splitlines()[-1]
        self.assertEqual(last, "demo: as expected: 2 charges without the fix, 1 with it")
        execs = [call for call in self.calls() if " matrix " in call]
        self.assertEqual(len(execs), 2)
        for fix, call in zip(("none", "both"), execs, strict=True):
            self.assertIn(f"matrix full --cell sync/{fix}/T4 --shard 1/30 --prefix ", call)
        self.nothing_left()

    def test_a_demonstration_that_shows_something_else_says_so(self) -> None:
        for env in ({"STUB_CHARGES_both": "2"}, {"STUB_CHARGES_none": "1"}, {"STUB_RESTARTS": "0"}):
            with self.subTest(env):
                shutil.rmtree(self.here / "out", ignore_errors=True)
                result = self.script("demo", **env)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn("demo: NOT as expected", result.stdout)
                self.assertNotIn("demo: as expected", result.stdout)
                # The rows are shown, and nothing explains what did not happen.
                self.assertIn("payments.charge  row id-1", result.stdout)
                self.assertNotIn("killed", result.stdout)
                self.assertNotIn("restarted agent", result.stdout)

    def test_a_demonstration_whose_run_failed_is_not_as_expected(self) -> None:
        # The harness ends with 1 for a run it made and that ended `run_failed`.
        result = self.script("demo", STUB_MATRIX="1")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("payments.charge  row id-1", result.stdout)
        self.assertIn("A run failed, or did not end as the experiment expects.", result.stdout)
        self.assertIn("demo: NOT as expected", result.stdout)
        self.assertNotIn("killed", result.stdout)
        self.nothing_left()

    def test_demo_says_that_only_the_fixed_agent_had_a_record_of_the_charge(self) -> None:
        # ADR 0007: at T4 the intent log holds the reply already, and no checkpoint does.
        said = " ".join(self.script("demo").stdout.split())
        story, _, rest = said.partition("1. Without the fix")
        without, _, with_fix = rest.partition("2. With the fix")
        self.assertIn("before the agent's checkpoint of that step is saved", story)
        self.assertNotIn("log", story + without)
        self.assertIn("had written the charge's result in its intent log before", with_fix)
        self.assertIn("did not pay again", with_fix)

    def test_out_is_kept_out_of_git_unless_it_says_otherwise(self) -> None:
        ignore = self.here / "out" / ".gitignore"
        self.script("demo")
        self.assertEqual(ignore.read_text(encoding="utf-8"), "*\n")
        shutil.rmtree(self.here / "out")
        ignore.parent.mkdir()
        ignore.write_text("mine\n", encoding="utf-8")
        self.assertEqual(self.script("demo").returncode, 0)
        self.assertEqual(ignore.read_text(encoding="utf-8"), "mine\n")

    def test_the_stack_is_told_its_commit_and_its_image(self) -> None:
        self.script("demo", EOA_GIT_SHA="f" * 40, EOA_TAG="other")
        told = json.loads((self.state / "up").read_text(encoding="utf-8"))
        self.assertEqual(told, [COMMIT, IMAGE_ID, IMAGE.partition(":")[2]])
        up = [call for call in self.calls() if " up " in call]
        self.assertEqual(up, [f"{COMPOSE} up --detach --wait --wait-timeout 180"])
        down = [call for call in self.calls() if " down " in call]
        self.assertEqual(down, [f"{COMPOSE} down --volumes --remove-orphans"])

    def test_the_files_are_the_caller_s_in_out_mounted_with_z(self) -> None:
        self.script("demo")
        mounts = [call for call in self.calls() if " -v " in call]
        self.assertTrue(mounts)
        for call in mounts:
            self.assertIn(f"--user {os.getuid()}:{os.getgid()} -v {self.here}/out:/out:z ", call)
            for option in ("--rm", "--network none", "--read-only", "--cap-drop ALL"):
                self.assertIn(option, call)
        files = [path for path in (self.here / "out").rglob("*") if path.is_file()]
        names = sorted({path.name for path in files})
        self.assertEqual(names, [".gitignore", "ledger.csv", "verdict.json"])
        self.assertEqual({path.stat().st_uid for path in files}, {os.getuid()})
        # Nothing else of the machine is mounted, in any call.
        others = [call for call in self.calls() if "--volume " in call or "--mount" in call]
        self.assertEqual(others, [])

    def test_under_a_rootless_docker_the_caller_is_the_container_s_root(self) -> None:
        info = self.env["STUB_INFO"].replace("name=seccomp", "name=rootless")
        self.script("demo", STUB_INFO=info)
        mounts = [call for call in self.calls() if " -v " in call]
        self.assertTrue(mounts and all(" --user 0:0 " in call for call in mounts), mounts)

    def test_smoke_and_cell_are_compared_with_the_published_table(self) -> None:
        for args, matrix in (
            (("smoke",), "matrix smoke --prefix"),
            (("cell", "sync/none/T4"), "matrix full --cell sync/none/T4 --prefix"),
        ):
            for frozen, status, words in ((0, 0, "as published"), (10, 1, "NOT as published")):
                with self.subTest(args, frozen=frozen):
                    shutil.rmtree(self.here / "out", ignore_errors=True)
                    result = self.script(*args, STUB_FROZEN=str(frozen))
                    self.assertEqual(result.returncode, status, result.stdout + result.stderr)
                    self.assertTrue([call for call in self.calls() if matrix in call])
                    self.assertIn("frozen: agree cells.csv matrix-cells-arm64.csv", result.stdout)
                    self.assertIn(f"{' '.join(args)}: {words}", result.stdout)
        self.nothing_left()

    def test_a_run_off_its_expectation_is_not_as_published(self) -> None:
        for args in (("smoke",), ("cell", "sync/none/T4"), ("full",)):
            with self.subTest(args):
                shutil.rmtree(self.here / "out", ignore_errors=True)
                result = self.script(*args, STUB_MATRIX="1")
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn(f"{' '.join(args)}: NOT as published", result.stdout)

    def test_a_docker_that_ends_with_1_is_never_a_result(self) -> None:
        # 1 is Docker's own status for many a failure, such as a connection that is lost.
        commands = (("smoke",), ("cell", "sync/none/T4"), ("full",))
        cases = [(args, fail) for args in commands for fail in (" matrix ", "checker.frozen")]
        cases += [(("demo",), " matrix "), (("verify",), "checker.frozen")]
        for args, fail in cases:
            with self.subTest(args, fail=fail):
                shutil.rmtree(self.here / "out", ignore_errors=True)
                result = self.script(*args, STUB_FAIL=fail, STUB_STATUS="1")
                self.assert_fails(result, "could not be")
                self.assertNotIn("NOT as", result.stdout)
                self.nothing_left()

    def test_a_cell_that_is_none_is_refused_before_a_stack_starts(self) -> None:
        self.assert_fails(self.script("cell", "sync"), "sync is no cell of the experiment")
        self.assertFalse([call for call in self.calls() if " up " in call])
        self.nothing_left()

    def test_a_docker_that_fails_is_not_a_cell_that_does_not_exist(self) -> None:
        for status in ("1", "70", "125"):
            with self.subTest(status):
                result = self.script("cell", "sync/none/T4", STUB_LIST=status)
                self.assert_fails(result, "the name of the cell could not be checked")
                self.assertNotIn("is no cell", result.stderr)

    def test_full_runs_the_ten_parts_the_published_matrix_ran(self) -> None:
        text = (ROOT / "experiments" / "matrix.yaml").read_text(encoding="utf-8")
        full = text.partition("\n  full:\n")[2]
        self.assertRegex(full, r"\A    runs: 30\n    shards: 10\n")
        result = self.script("full")
        # The stand-in gives every part the same run, which tar writes again.
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        shards = [re.findall(r"--shard (\S+)", call) for call in self.calls() if " matrix " in call]
        self.assertEqual(shards, [[f"{n}/10"] for n in range(1, 11)])
        self.assertEqual(len([call for call in self.calls() if " down " in call]), 10)
        self.assertIn("full: as published", result.stdout)

    def test_the_stack_goes_whatever_fails(self) -> None:
        for fail in ("create ", " up ", " matrix ", "runner tar ", " -v ", "ps -a"):
            with self.subTest(fail):
                shutil.rmtree(self.here / "out", ignore_errors=True)
                result = self.script("smoke", STUB_FAIL=fail, STUB_STATUS="2")
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.nothing_left()

    def test_a_stack_that_does_not_go_is_said_and_fails(self) -> None:
        result = self.script("demo", STUB_FAIL=" down ")
        self.assert_fails(result, "eoa-grader was not removed whole")
        self.assertNotIn("as expected", result.stdout)

    def test_a_signal_takes_the_stack_down(self) -> None:
        for number in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM):
            with self.subTest(number.name):
                (self.state / "up").unlink(missing_ok=True)
                running = subprocess.Popen(
                    ["sh", str(self.tree / "scripts" / "reproduce.sh"), "demo"],
                    cwd=self.here,
                    env=self.env | {"STUB_HANG": "1"},
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                deadline = time.monotonic() + 20
                while not (self.state / "up").exists() and time.monotonic() < deadline:
                    time.sleep(0.02)
                running.send_signal(number)
                self.assertEqual(running.wait(timeout=20), 128 + number)
                self.nothing_left()

    def test_output_nobody_reads_any_more_still_ends_with_nothing_left(self) -> None:
        # As in `reproduce.sh demo | head -1`, and with `2>&1` before the pipe; also where `sh` is
        # bash, as on Fedora and macOS, whose failed write stays in its buffer.
        bash = self.tmp / "bash as" / "sh"
        bash.parent.mkdir()
        bash.symlink_to(str(shutil.which("bash")))
        for shell, both, command in itertools.product(
            ("sh", str(bash)), (False, True), ("demo", "full", "smoke", "cell", "verify")
        ):
            with self.subTest(command, shell=shell, both=both):
                (self.state / "calls").unlink(missing_ok=True)
                reader, writer = os.pipe()
                os.close(reader)
                try:
                    done = subprocess.run(
                        [
                            shell,
                            str(self.tree / "scripts" / "reproduce.sh"),
                            command,
                            *(["sync/none/T4"] if command == "cell" else []),
                        ],
                        cwd=self.here,
                        # The container of verify is still there when Docker's client has ended.
                        env=self.env | {"STUB_CUT": "files stay"},
                        stdout=writer,
                        stderr=writer if both else subprocess.DEVNULL,
                        check=False,
                    )
                finally:
                    os.close(writer)
                try:
                    # Never 0, and never 1, which is a result. Which other one it is depends on
                    # who meets the closed pipe first, the shell or Docker: none is promised.
                    self.assertIn(done.returncode, (2, 141))
                    self.nothing_left()
                    # These two write nothing before their stack is up, and took it down.
                    down = [call for call in self.calls() if " down " in call]
                    self.assertEqual(len(down), int(command in ("smoke", "cell")))
                finally:
                    for name in ("stack", "lock", "files"):
                        (self.state / name).unlink(missing_ok=True)

    def test_a_tool_that_fails_is_never_a_result(self) -> None:
        # 1 says "not as published", and many a tool ends with 1.
        self.refuses("cat", "/rows-none")
        result = self.script("demo")
        self.assert_fails(result, "the command could not be carried out")
        self.assertIn("cat: Permission denied", result.stderr)
        self.nothing_left()

    def test_a_stack_that_is_there_is_not_touched(self) -> None:
        (self.state / "stack").touch()
        self.assert_fails(self.script("demo"), "sh scripts/reproduce.sh clean")
        self.assertTrue((self.state / "stack").exists())

    def test_of_two_runs_started_together_one_runs_and_the_other_touches_nothing(self) -> None:
        both = [
            subprocess.Popen(
                ["sh", str(self.tree / "scripts" / "reproduce.sh"), "demo"],
                cwd=self.here,
                env=self.env | {"STUB_HANG": "1"},
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                text=True,
            )
            for _ in range(2)
        ]
        ended = [(each.communicate(timeout=30)[1], each.returncode) for each in both]
        self.assertEqual(sorted(status for _, status in ended), [0, 2], ended)
        (lost,) = [said for said, status in ended if status == 2]
        self.assertIn("another command of this script is running", lost)
        for word in (" up ", " down "):
            self.assertEqual(len([call for call in self.calls() if word in call]), 1, word)
        self.nothing_left()

    def test_a_lock_that_is_there_is_never_removed_by_another_command(self) -> None:
        (self.state / "lock").touch()
        for args in (("demo",), ("smoke",), ("cell", "sync/none/T4"), ("full",), ("verify",)):
            with self.subTest(args):
                self.assert_fails(self.script(*args), "sh scripts/reproduce.sh clean")
                self.assertTrue((self.state / "lock").exists())
        self.assertFalse([call for call in self.calls() if call.split()[0] in ("run", "rm")])

    def test_a_directory_docker_cannot_mount_is_refused(self) -> None:
        self.here = self.tmp / "a:b"
        self.here.mkdir()
        self.assert_fails(self.script("demo"), "a colon in its name")


class Verify(Script):
    def test_verify_gives_the_published_files_to_the_image_with_no_network_or_mount(self) -> None:
        self.has_image()
        result = self.script("verify", STUB_COMPOSE="")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        (run,) = [call for call in self.calls() if call.startswith("run ")]
        self.assertIn("--network none", run)
        self.assertNotIn(" -v ", run)
        self.assertTrue(run.endswith("python -m eoa.checker.frozen verify results"))
        listed = subprocess.run(
            ["tar", "-tf", str(self.state / "archive")], capture_output=True, text=True, check=True
        ).stdout.splitlines()
        for path in (self.tree / "experiments" / "results").rglob("*.csv"):
            self.assertIn(path.relative_to(self.tree / "experiments").as_posix(), listed)
        # Neither Compose nor the network is asked for.
        verbs = {call.split()[0] for call in self.calls()}
        self.assertEqual(verbs, {"info", "image", "create", "ps", "run", "rm"})
        self.nothing_left()

    def test_a_status_of_docker_is_never_the_script_s(self) -> None:
        self.has_image()
        for status in ("1", "70", "125", "137"):
            with self.subTest(status):
                result = self.script("verify", STUB_FROZEN=status)
                self.assert_fails(result, "the published results could not be computed again")
        self.nothing_left()

    def test_a_container_a_stopped_command_left_is_named_with_clean(self) -> None:
        self.has_image()
        (self.state / "files").touch()
        result = self.script("verify")
        self.assert_fails(result, "eoa-grader-files is there already")
        self.assertIn("sh scripts/reproduce.sh clean", result.stderr)
        self.assertTrue((self.state / "files").exists())

    def test_the_status_of_the_verification_is_the_script_s(self) -> None:
        self.has_image()
        for given, status in ((10, 1), (2, 2)):
            with self.subTest(status):
                self.assertEqual(self.script("verify", STUB_FROZEN=str(given)).returncode, status)

    def test_without_the_published_files_nothing_is_verified(self) -> None:
        self.has_image()
        shutil.rmtree(self.tree / "experiments")
        self.assert_fails(self.script("verify"), "the published results are not in")


class Clean(Script):
    def test_clean_removes_what_a_run_left_by_its_name_and_says_so(self) -> None:
        self.has_image()
        (self.state / "stack").touch()
        (self.state / "files").touch()
        (self.state / "lock").touch()
        (self.here / "out").mkdir()
        result = self.script("clean")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(
            result.stdout.splitlines(),
            [
                "clean: removing from the containers eoa-grader-runner-1",
                "clean: removing from the networks eoa-grader_stack",
                "clean: removing from the containers eoa-grader-files",
                "clean: removing from the containers eoa-grader-lock",
                "clean: the image stays: `clean --images` removes it too",
                "clean: the runs in ./out stay: they are yours",
            ],
        )
        self.assertFalse((self.state / "files").exists())
        self.assertTrue((self.state / "image").exists())
        self.assertTrue((self.here / "out").exists())
        self.nothing_left()

    def test_clean_without_compose_removes_what_verify_left(self) -> None:
        # verify needs no Compose, so what a killed one left must go without it too.
        for name in ("files", "lock"):
            (self.state / name).touch()
        result = self.script("clean", STUB_COMPOSE="")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.nothing_left()

    def test_clean_without_compose_says_that_the_stack_is_still_there(self) -> None:
        for name in ("stack", "files", "lock"):
            (self.state / name).touch()
        result = self.script("clean", STUB_COMPOSE="")
        self.assert_fails(result, "the stack of eoa-grader is still there")
        self.assertIn("docker-compose-v2 (Ubuntu's Docker)", result.stderr)
        self.assertNotIn("eoa-grader-runner-1", result.stdout)
        self.assertTrue((self.state / "stack").exists())
        (self.state / "stack").unlink()
        self.nothing_left()

    def test_clean_with_nothing_there_removes_nothing(self) -> None:
        self.commit_file.unlink()
        result = self.script("clean")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("clean: nothing of eoa-grader is left", result.stdout)
        self.assertFalse([call for call in self.calls() if " rm" in call or " down " in call])

    def test_clean_images_removes_the_image_of_this_commit_alone(self) -> None:
        self.has_image()
        result = self.script("clean", "--images")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"image rm {IMAGE}", self.calls())
        again = self.script("clean", "--images")
        self.assertIn(f"clean: the image {IMAGE} is not here", again.stdout)

    def test_clean_images_removes_what_load_pulled_by_its_digest(self) -> None:
        # Docker keeps the layers as long as one name is left, and a digest is one.
        (self.tree / "IMAGE").write_text(RELEASED + "\n", encoding="utf-8")
        self.script("load")
        result = self.script("clean", "--images")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"clean: removing the image {RELEASED}", result.stdout)
        removed = [call for call in self.calls() if call.startswith("image rm")]
        self.assertEqual(removed, [f"image rm {IMAGE}", f"image rm {RELEASED}"])
        # Nothing is left to remove the second time.
        self.assertEqual(self.script("clean", "--images").returncode, 0)
        removed_twice = [call for call in self.calls() if call.startswith("image rm")]
        self.assertEqual(removed_twice, removed)

    def test_the_script_never_prunes_and_never_uses_sudo(self) -> None:
        code = [
            line
            for line in SCRIPT.read_text(encoding="utf-8").splitlines()
            if not line.lstrip().startswith("#")
        ]
        self.assertFalse([line for line in code if " prune" in line])
        # sudo is only ever printed, for the reader to run.
        self.assertFalse([line for line in code if re.match(r"\s*(if |! )*sudo ", line)])


class Guide(Script):
    """docs/REPRODUCE.md gives, after each command, the exact output of the script."""

    def after(self, command: str) -> list[str]:
        """The lines of the output block that follows `command` in the guide."""
        text = GUIDE.read_text(encoding="utf-8")
        shown = text.partition(f"```sh\nsh scripts/reproduce.sh {command}\n```\n")[2]
        self.assertTrue(shown, f"the guide does not show: {command}")
        return shown.partition("```text\n")[2].partition("\n```")[0].splitlines()

    def same(self, shown: list[str], printed: str) -> None:
        """Equal once what differs between two machines or two runs is written `<...>`."""
        for pattern, name in (
            (r"\b\d{8}T\d{6}Z\b", "<time>"),
            (r"row [^ ,<]+,", "row <id>,"),
            (COMMIT, "<commit>"),
            (IMAGE, "eoa-app:<commit>"),
            (re.escape(str(self.tmp)), "<directory>"),
            (r"Engine [\d.]+", "Engine <version>"),
            (r"Compose [\d.]+", "Compose <version>"),
            (r"arm64, \d+ CPUs, \d+ MB", "<architecture>, <n> CPUs, <n> MB"),
        ):
            printed = re.sub(pattern, name, printed)
        self.assertEqual(shown, printed.rstrip("\n").splitlines())

    def test_check_demo_and_clean_print_what_the_guide_shows(self) -> None:
        self.same(self.after("check"), self.script("check").stdout)
        self.has_image()
        self.same(self.after("demo"), self.script("demo").stdout)
        self.same(self.after("clean"), self.script("clean").stdout)

    def test_the_output_of_verify_is_the_one_its_own_test_holds(self) -> None:
        held = (ROOT / "tests" / "unit" / "checker" / "test_frozen.py").read_text(encoding="utf-8")
        shown = self.after("verify")
        self.assertEqual(len(shown), 7)
        for line in shown:
            with self.subTest(line):
                self.assertIn(line, held)

    def test_the_output_of_smoke_is_the_published_table_s(self) -> None:
        text = (ROOT / "experiments" / "matrix.yaml").read_text(encoding="utf-8")
        smoke = text.partition("\n  smoke:\n")[2].partition("    expect:\n")[0]
        cells = set(re.findall(r"^      - (\S+)$", smoke, flags=re.MULTILINE))
        self.assertEqual(len(cells), 8)
        table = ROOT / "experiments" / "results" / "matrix-cells-arm64.csv"
        with table.open(encoding="utf-8", newline="") as file:
            rows = {f"{r['durability']}/{r['fix']}/{r['fault']}": r for r in csv.DictReader(file)}
        # In the order of the table, which is the order of the comparison.
        expected = [
            f"w1/{cell}: same: a duplicate in {int(row['duplicate_runs']) // 10} of 3 runs here,"
            f" in {row['duplicate_runs']} of 30 published"
            for cell, row in rows.items()
            if cell in cells
        ]
        shown = self.after("smoke")
        self.assertEqual(shown[:-3], expected)
        self.assertEqual(
            shown[-3:],
            [
                "agree: 8 of 8 cells are as published",
                "The runs are in out/<time>",
                "smoke: as published",
            ],
        )

    def test_the_guide_has_every_command(self) -> None:
        text = GUIDE.read_text(encoding="utf-8")
        listed = re.findall(r"^  (\w+) ", self.script("help").stdout, flags=re.MULTILINE)
        for command in listed:
            with self.subTest(command):
                self.assertIn(f"\nsh scripts/reproduce.sh {command}", text)


if __name__ == "__main__":
    unittest.main()
