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
NO_CACHE = shutil.ignore_patterns("__pycache__")
COMMIT = "0123456789abcdef0123456789abcdef01234567"
IMAGE = "eoa-app:0123456789ab"
MODEL_IMAGE = "eoa-llm:0123456789ab"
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
llm, application, removing = state / "llm", state / "application", state / "removing"
containers = {"eoa-grader-files": state / "files", "eoa-grader-lock": state / "lock"}
LOCK_ID = "1" * 64

def ref(name):
    return released if "@sha256:" in name else llm if name.startswith("eoa-llm:") else image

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
    if rest[1] == "eoa-app-local":
        if "up" in rest:
            names = ("EOA_TAG", "EOA_APP_PORT", "EOA_PG_PASSWORD")
            application.write_text(json.dumps([os.environ.get(name) for name in names]))
        elif "down" in rest:
            application.unlink(missing_ok=True)
        return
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
    if command[:2] == ["python", "/app/docker/llm/pins.py"]:
        pins = os.environ["STUB_TREE"] + command[1].removeprefix("/app")
        raise SystemExit(subprocess.run([sys.executable, pins, *command[2:]]).returncode)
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
        mapped = [each.replace("/out/", f"{host}/", 1) for each in command]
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
elif first == "version":
    print("linux/arm64")
elif first in ("build", "tag"):
    (llm if " eoa-llm:" in line else image).touch()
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
elif first == "rm" and args[-1] == "eoa-grader-files" and "STUB_REMOVING" in os.environ:
    # As Docker does it for a container started with --rm that has just ended: it refuses a second
    # removal, and lists the container until the first one is done, here after so many looks.
    removing.write_text(os.environ["STUB_REMOVING"])
    print("removal of container eoa-grader-files is already in progress", file=sys.stderr)
    raise SystemExit(1)
elif first == "rm":
    containers["eoa-grader-lock" if args[-1] == LOCK_ID else args[-1]].unlink()
elif first == "ps" and "name=" in line:
    if removing.exists():
        looks = int(removing.read_text()) - 1
        removing.write_text(str(looks))
        if looks < 0:
            containers["eoa-grader-files"].unlink(missing_ok=True)
    for name, there in containers.items():
        if f"name=^/{name}$" in args and there.exists():
            print(name)
elif "com.docker.compose.project=eoa-app-local" in line:
    if application.exists() and "{{.Ports}}" in line:
        port = json.loads(application.read_text())[1]
        print(f"127.0.0.1:{port}->8000/tcp")
    elif application.exists() and first == "ps":
        print("eoa-app-local-web-1")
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
        results = self.tree / "experiments" / "results"
        shutil.copytree(ROOT / "experiments" / "results", results, ignore=NO_CACHE)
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
            "STUB_TREE": str(self.tree),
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
            listed,
            ["check", "load", "build", "demo", "smoke", "cell", "full", "verify", "app", "clean"],
        )
        self.assertEqual(self.calls(), [])

    def test_a_wrong_command_line_is_refused_with_the_usage(self) -> None:
        for args in (
            (),
            ("start",),
            ("demo", "x"),
            ("cell",),
            ("cell", "a", "b"),
            ("clean", "x"),
            ("app", "x"),
            ("app", "stop", "x"),
        ):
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

    def test_clean_images_removes_the_model_service_s_image_too(self) -> None:
        for name in ("image", "llm"):
            (self.state / name).touch()
        result = self.script("clean", "--images")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"clean: removing the image {MODEL_IMAGE}", result.stdout)
        self.assertFalse((self.state / "llm").exists())

    def quick(self) -> None:
        """A `sleep` that waits for nothing."""
        (self.bin / "sleep").write_text("#!/bin/sh\n", encoding="utf-8")
        (self.bin / "sleep").chmod(0o755)

    def test_a_container_docker_is_still_removing_is_waited_for(self) -> None:
        # #222: Docker refuses to remove what it is removing already, and lists it meanwhile.
        self.quick()
        (self.state / "files").touch()
        result = self.script("clean", STUB_REMOVING="3")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("was not removed", result.stderr)
        self.nothing_left()

    def test_a_command_whose_container_is_still_being_removed_does_not_call_it_left(self) -> None:
        self.quick()
        self.has_image()
        reader, writer = os.pipe()
        os.close(reader)
        try:
            done = subprocess.run(
                ["sh", str(self.tree / "scripts" / "reproduce.sh"), "verify"],
                cwd=self.here,
                env=self.env | {"STUB_CUT": "files stay", "STUB_REMOVING": "3"},
                stdout=writer,
                stderr=subprocess.PIPE,
                text=True,
                check=False,
            )
        finally:
            os.close(writer)
        self.assertNotIn("was not removed", done.stderr)
        self.nothing_left()

    def test_a_container_that_stays_is_said_with_docker_s_own_reason(self) -> None:
        self.quick()
        (self.state / "files").touch()
        result = self.script("clean", STUB_REMOVING="999")
        self.assert_fails(result, "eoa-grader-files was not removed")
        self.assertIn("is already in progress", result.stderr)

    def test_the_script_never_prunes_and_never_uses_sudo(self) -> None:
        code = [
            line
            for line in SCRIPT.read_text(encoding="utf-8").splitlines()
            if not line.lstrip().startswith("#")
        ]
        self.assertFalse([line for line in code if " prune" in line])
        # sudo is only ever printed, for the reader to run.
        self.assertFalse([line for line in code if re.match(r"\s*(if |! )*sudo ", line)])


class TheApplication(Script):
    """`app`: one command starts the application from the unpacked archive (#19, AC6)."""

    UP = "up --detach --wait --wait-timeout 900"

    def setUp(self) -> None:
        super().setUp()
        self.has_image()
        # What the archive holds of the application; it has no Git history.
        shutil.copytree(ROOT / "docker" / "llm", self.tree / "docker" / "llm", ignore=NO_CACHE)
        shutil.copy(ROOT / "docker" / "pull.sh", self.tree / "docker")
        self.secrets = self.tree / ".eoa-app"
        self.password_file = self.secrets / "eoa-app-local.env"

    def password(self) -> str:
        text = self.password_file.read_text(encoding="utf-8")
        found = re.fullmatch(r"EOA_PG_PASSWORD=([0-9a-f]{64})\n", text)
        self.assertIsNotNone(found, "the password's file has another form")
        return found[1] if found else ""

    def model_builds(self) -> list[str]:
        return [call for call in self.calls() if call.startswith("build ") and " eoa-llm:" in call]

    def nothing_started(self) -> None:
        self.assertEqual(self.model_builds(), [])
        self.assertFalse((self.state / "application").exists())

    def test_one_command_builds_the_model_service_and_starts_the_stack(self) -> None:
        result = self.script("app", EOA_PG_PASSWORD="exported", EOA_TAG="other")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(
            result.stdout.splitlines()[-2:],
            [
                "app: open http://127.0.0.1:8000 in a browser",
                "app: stop and remove it with: sh scripts/reproduce.sh app stop",
            ],
        )
        # The tag is the commit's of the file COMMIT, and Compose gets the password from the file.
        told = json.loads((self.state / "application").read_text(encoding="utf-8"))
        self.assertEqual(told, [IMAGE.partition(":")[2], "8000", None])
        self.assertIn(
            f"compose -p eoa-app-local --env-file {self.password_file}"
            f" -f deploy/compose.app.yaml {self.UP}",
            self.calls(),
        )
        (build,) = self.model_builds()
        pins = (ROOT / "docker" / "llm" / "pins.env").read_text(encoding="utf-8")
        for name in ("MODEL_REVISION", "MODEL_SHA256", "MODEL_LICENSE"):
            (value,) = re.findall(rf"^{name}=(\S+)$", pins, re.M)
            self.assertIn(f"--build-arg={name}={value}", build)
        self.assertTrue(
            build.endswith(f"-f docker/llm/Dockerfile -t {MODEL_IMAGE} docker/llm"), build
        )
        self.nothing_left()

    def test_it_says_what_is_downloaded_and_the_licence_before_it_starts_to(self) -> None:
        said = self.script("app").stdout
        self.assertIn("2.1 GB", said)
        self.assertIn("Qwen RESEARCH LICENSE AGREEMENT", said)

    def test_the_start_is_the_one_of_the_makefile(self) -> None:
        make = (ROOT / "Makefile").read_text(encoding="utf-8")
        self.assertIn(f"$(APP_FILE) {self.UP} ", make)
        for text in (
            "APP_FILE = -f deploy/compose.app.yaml",
            "IT_PROJECT = eoa-app-$(IT_ID)",
            "APP_SECRETS ?= .eoa-app",
            "APP_ENV = $(APP_SECRETS)/$(IT_PROJECT).env",
        ):
            self.assertIn(text, make)

    def test_the_password_is_private_and_never_printed(self) -> None:
        result = self.script("app")
        password = self.password()
        self.assertEqual(self.password_file.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.secrets.stat().st_mode & 0o777, 0o700)
        self.assertEqual((self.secrets / ".gitignore").read_text(encoding="utf-8"), "*\n")
        self.assertNotIn(password, result.stdout + result.stderr + "\n".join(self.calls()))

    def test_a_second_start_builds_nothing_and_keeps_the_password(self) -> None:
        self.script("app")
        password = self.password()
        (self.state / "calls").unlink()
        result = self.script("app")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.password(), password)
        calls = self.calls()
        self.assertFalse([call for call in calls if call.startswith(("build ", "pull ", "load "))])
        # The port is in use by this very application, and is not asked for.
        self.assertFalse([call for call in calls if " -p 127.0.0.1:" in call])

    def test_without_the_image_it_loads_the_one_of_the_archive(self) -> None:
        (self.state / "image").unlink()
        (self.tree / "images").mkdir()
        (self.tree / "images" / "eoa-app-arm64.tar.gz").touch()
        result = self.script("app")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(f"load: {IMAGE} is here", result.stdout)
        self.assertNotIn("build: ", result.stdout)

    def test_without_an_image_to_load_it_builds_it_from_source(self) -> None:
        for released in (False, True):
            with self.subTest(released=released):
                (self.state / "image").unlink(missing_ok=True)
                if released:
                    (self.tree / "IMAGE").write_text(RELEASED + "\n", encoding="utf-8")
                # A released image may not be public yet: its pull then fails.
                result = self.script("app", STUB_FAIL=f"pull {RELEASED}")
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn(f"build: {IMAGE} is built from this tree", result.stdout)
                self.assertEqual("was not pulled" in result.stderr, released)

    def test_what_is_missing_is_named_before_anything_is_built(self) -> None:
        info = self.env["STUB_INFO"]
        for env, words in (
            ({"STUB_INFO": info.replace("28.1.1", "24.0.7")}, "24.0.7 is too old"),
            ({"STUB_INFO": info.replace("|8|", "|2|")}, "Docker has 2 CPUs"),
            ({"STUB_COMPOSE": ""}, "docker-compose-plugin"),
            ({"EOA_APP_PORT": "80a"}, "EOA_APP_PORT=80a is no port"),
            ({"EOA_APP_PORT": "70000"}, "EOA_APP_PORT=70000 is no port"),
            ({"STUB_FAIL": " -p 127.0.0.1:8000:8000 "}, "EOA_APP_PORT=9000 sh scripts/"),
            ({"STUB_FAIL": "buildx version"}, "docker-buildx-plugin"),
        ):
            with self.subTest(words):
                self.assert_fails(self.script("app", **env), words)
                self.nothing_started()
                self.nothing_left()

    def test_little_memory_is_a_warning_alone(self) -> None:
        info = self.env["STUB_INFO"].replace("|16000000000|", "|7600000000|")
        result = self.script("app", STUB_INFO=info)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Docker has 7600 MB of memory", result.stderr)

    def test_another_port_is_the_browser_s_too(self) -> None:
        result = self.script("app", EOA_APP_PORT="9000")
        self.assertIn("app: open http://127.0.0.1:9000 in a browser", result.stdout)
        told = json.loads((self.state / "application").read_text(encoding="utf-8"))
        self.assertEqual(told[1], "9000")

    def test_a_start_that_fails_is_left_for_its_logs_and_says_how_to_remove_it(self) -> None:
        result = self.script("app", STUB_FAIL=self.UP)
        self.assert_fails(result, "docker compose -p eoa-app-local logs")
        self.assertIn("sh scripts/reproduce.sh app stop", result.stderr)
        self.assertNotIn("open http", result.stdout)
        self.assertFalse([call for call in self.calls() if " down " in call])
        self.nothing_left()

    def test_a_model_service_that_is_not_built_starts_nothing(self) -> None:
        result = self.script("app", STUB_FAIL="-t eoa-llm:")
        self.assert_fails(result, "the model service was not built")
        self.assertFalse((self.state / "application").exists())
        self.nothing_left()

    def test_stop_removes_the_stack_and_its_password(self) -> None:
        self.script("app")
        # A checkout's or an archive's: what is there is removed without asking for the commit.
        self.commit_file.unlink()
        result = self.script("app", "stop")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(
            "compose -p eoa-app-local -f deploy/compose.app.yaml down --volumes --remove-orphans",
            self.calls(),
        )
        self.assertFalse((self.state / "application").exists())
        self.assertFalse(self.secrets.exists())
        self.assertIn("app: removed, with its accounts, its orders and its password", result.stdout)
        self.assertEqual(self.script("app", "stop").returncode, 0)

    def test_stop_keeps_what_another_start_wrote(self) -> None:
        self.script("app")
        other = self.secrets / "eoa-app-other.env"
        other.write_text("EOA_PG_PASSWORD=x\n", encoding="utf-8")
        self.assertEqual(self.script("app", "stop").returncode, 0)
        self.assertEqual({path.name for path in self.secrets.iterdir()}, {".gitignore", other.name})

    def test_a_stack_that_does_not_go_keeps_its_password(self) -> None:
        self.script("app")
        self.assert_fails(self.script("app", "stop", STUB_FAIL=" down "), "was not removed whole")
        self.password()

    def test_it_needs_neither_make_nor_git_nor_python3(self) -> None:
        tools = "sh dirname mktemp rm cat grep tar id awk od tr mkdir mv rmdir tail true"
        for name in tools.split():
            (self.bin / name).symlink_to(str(shutil.which(name)))
        self.env["PATH"] = str(self.bin)
        result = self.script("app")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("not found", result.stderr)
        self.assertEqual(self.script("app", "stop").returncode, 0)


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

    def archive_section(self) -> str:
        text = (ROOT / "README.md").read_text(encoding="utf-8")
        found = text.partition("\n## If You Have the Submitted Archive\n")[2]
        self.assertTrue(found, "README.md has no section for the submitted archive")
        return found.partition("\n## ")[0]

    def test_ac3_the_readme_ends_each_level_with_the_output_of_the_guide(self) -> None:
        # The guide's blocks are held equal to the script's output above; the README shows ends.
        text = self.archive_section()
        for command in ("demo", "verify", "smoke", "cell sync/none/T4", "full", "app"):
            with self.subTest(command):
                shown = text.partition(f"```sh\nsh scripts/reproduce.sh {command}\n```\n")[2]
                self.assertTrue(shown, "not in the README")
                block = shown.partition("```text\n")[2].partition("\n```")[0].splitlines()
                self.assertTrue(block)
                self.assertEqual(block, self.after(command)[-len(block) :])

    def test_ac3_the_readme_says_what_the_machine_needs(self) -> None:
        text = self.archive_section()
        for words in (
            "Linux",
            "Docker Engine 24 or later",
            "2 CPUs",
            "4 GB of memory",
            "10 GB",
            "Windows",
            "Podman",
            "sh scripts/reproduce.sh app stop",
            "sha256sum --check",
        ):
            with self.subTest(words):
                self.assertIn(words, text)
        self.assertEqual(text.splitlines().count("<!-- image digest -->"), 1)

    def test_ac7_the_readme_says_what_the_first_start_downloads(self) -> None:
        text = self.archive_section()
        testing = (ROOT / "docs" / "testing.md").read_text(encoding="utf-8")
        for words in ("Qwen2.5-3B-Instruct", "2.1 GB", "65 min 42 s"):
            with self.subTest(words):
                self.assertIn(words, text)
        self.assertIn("65 min 42 s", testing)
        self.assertIn("Qwen RESEARCH LICENSE AGREEMENT", text)
        self.assertIn("research and evaluation only", text)

    def test_ac3_the_readme_s_help_names_the_archive_s_commands_beside_make_s(self) -> None:
        text = (ROOT / "README.md").read_text(encoding="utf-8")
        for title, commands in {
            "If the Application Runs on Another Machine": (
                "`EOA_APP_PORT=9000 sh scripts/reproduce.sh app`",
            ),
            "If It Does Not Work": (
                "`sh scripts/reproduce.sh app`",
                "`sh scripts/reproduce.sh app stop`",
            ),
        }.items():
            part = text.partition(f"\n### {title}\n")[2].partition("\n### ")[0]
            for command in commands:
                with self.subTest(title, command=command):
                    self.assertIn(command, part)

    def test_the_guide_has_every_command(self) -> None:
        text = GUIDE.read_text(encoding="utf-8")
        listed = re.findall(r"^  (\w+) ", self.script("help").stdout, flags=re.MULTILINE)
        for command in listed:
            with self.subTest(command):
                self.assertIn(f"\nsh scripts/reproduce.sh {command}", text)


if __name__ == "__main__":
    unittest.main()
