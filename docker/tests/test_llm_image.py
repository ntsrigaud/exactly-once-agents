"""The model service's image, `docker/llm/` (ticket 5.4, #168, AC1; ADR 0012, Section 9).

No CI job builds `eoa-llm`: it needs the network, about 2.1 GB of weights and the server's image.
The maintainer decides who does (ADR 0012, Section 10). So these tests check what is true without
a build: the pins file and its checker, the Dockerfile's text, the build's download step, run by a
shell against a server of the test, and the Makefile's targets against a stub `docker`. That the
image builds, starts and answers is shown on a machine that has it (docs/testing.md, The Model
Service).
"""

import contextlib
import hashlib
import http.server
import importlib.util
import io
import json
import os
import re
import runpy
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

import clean_environment  # noqa: F401

ROOT = Path(__file__).resolve().parents[2]
LLM = ROOT / "docker" / "llm"
DOCKERFILE = LLM / "Dockerfile"
NO_CACHE = shutil.ignore_patterns("__pycache__")
COMMIT = "0123456789abcdef0123456789abcdef01234567"
TARGETS = ("llm-pins", "llm-image", "llm-eval-orders", "llm-retention")

_spec = importlib.util.spec_from_file_location("eoa_llm_pins", LLM / "pins.py")
pins = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pins)

RECORDED = pins.read(pins.PINS)
LEFT = pins.placeholders(RECORDED)

# Values of the right form for every pin, none of them a real one.
COMPLETE = {
    **RECORDED,
    "LLAMA_DIGEST_AMD64": "sha256:" + "a" * 64,
    "LLAMA_LICENSE": "LicenseRef-server",
    "MODEL_SHA256": "b" * 64,
    "MODEL_SIZE_BYTES": "5",
    "MODEL_LICENSE": "LicenseRef-model",
}


def pins_text(values):
    return "".join(f"{name}={value}\n" for name, value in values.items())


def instructions(text):
    """The Dockerfile's instructions, one string each, continuation lines joined."""
    joined = re.sub(r"\\\n", " ", text)
    lines = [line.strip() for line in joined.splitlines()]
    return [line for line in lines if line and not line.startswith("#")]


def section(text, heading):
    parts = text.split(f"## {heading}\n")
    assert len(parts) == 2, f"no one section '## {heading}'"
    return parts[1].split("\n## ")[0]


class ThePinsFile(unittest.TestCase):
    def test_it_holds_every_pin_once_and_no_other(self):
        self.assertEqual(set(RECORDED), set(pins.RULES))

    def test_the_recorded_pins_are_the_ones_adr_0012_gives(self):
        (path,) = (ROOT / "docs" / "adr").glob("0012-*.md")
        adr = path.read_text(encoding="utf-8")
        for name in (
            "LLAMA_REPOSITORY",
            "LLAMA_BUILD",
            "LLAMA_DIGEST_ARM64",
            "MODEL_REPOSITORY",
            "MODEL_REVISION",
            "MODEL_FILE",
        ):
            with self.subTest(pin=name):
                self.assertIn(RECORDED[name], adr)

    def test_no_pin_is_malformed(self):
        self.assertEqual(pins.problems(RECORDED, None), [])

    def test_no_placeholder_remains(self):
        self.assertEqual(LEFT, [])

    def test_one_index_digest_is_the_value_for_both_architectures(self):
        self.assertEqual(RECORDED["LLAMA_DIGEST_AMD64"], RECORDED["LLAMA_DIGEST_ARM64"])


class ThePinsChecker(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.file = Path(tmp.name) / "pins.env"

    def run_main(self, command, values, *options):
        """(status, stdout, stderr) of pins.py on a file with these values."""
        self.file.write_text(pins_text(values), encoding="utf-8")
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            status = pins.main([command, "--file", str(self.file), *options])
        return status, out.getvalue(), err.getvalue()

    def test_a_placeholder_is_refused_by_its_name_with_what_gives_its_value(self):
        expected = {
            "LLAMA_DIGEST_AMD64": "docker buildx imagetools inspect ghcr.io/ggml-org/llama.cpp",
            "LLAMA_LICENSE": "https://github.com/ggml-org/llama.cpp/blob/4d2408eae/LICENSE",
            "MODEL_SHA256": "shasum -a 256 qwen2.5-3b-instruct-q4_k_m.gguf",
            "MODEL_SIZE_BYTES": "wc -c < qwen2.5-3b-instruct-q4_k_m.gguf",
            "MODEL_LICENSE": "https://huggingface.co/Qwen/Qwen2.5-3B-Instruct-GGUF/",
        }
        for name, how in expected.items():
            with self.subTest(pin=name):
                values = {**COMPLETE, name: pins.PLACEHOLDER}
                status, out, err = self.run_main("build-args", values, "--arch", "x86_64")
                self.assertEqual((status, out), (1, ""))
                self.assertIn(f"pins: {name} is not recorded", err)
                self.assertIn(how, err)
                self.assertIn("pins: 1 to fix before eoa-llm can be built", err)

    def test_a_missing_digest_is_looked_up_by_the_other_architectures(self):
        # One index lists both platforms, so the digest that is recorded leads to the other.
        for name, other, arch in (
            ("LLAMA_DIGEST_AMD64", "LLAMA_DIGEST_ARM64", "x86_64"),
            ("LLAMA_DIGEST_ARM64", "LLAMA_DIGEST_AMD64", "arm64"),
        ):
            with self.subTest(pin=name):
                values = {**COMPLETE, name: pins.PLACEHOLDER}
                _, _, err = self.run_main("build-args", values, "--arch", arch)
                self.assertIn(f"inspect ghcr.io/ggml-org/llama.cpp@{COMPLETE[other]} ", err)
                self.assertNotIn("recalled", err)

    def test_a_missing_and_a_malformed_value_are_refused(self):
        bad = {
            "LLAMA_DIGEST_ARM64": ("", "sha256:abc", "latest", "a" * 64),
            "MODEL_SHA256": ("", "b" * 63, "B" * 64, "sha256:" + "b" * 64),
            "MODEL_SIZE_BYTES": ("0", "1.9GB", "-1"),
            "MODEL_REVISION": ("main", "7dabda4"),
            "MODEL_LICENSE": ("$(id)", "a;b"),
        }
        for name, values in bad.items():
            for value in values:
                with self.subTest(pin=name, value=value):
                    status, out, err = self.run_main(
                        "build-args", {**COMPLETE, name: value}, "--arch", "arm64"
                    )
                    self.assertEqual((status, out), (1, ""))
                    self.assertIn(name, err)

    def test_each_architecture_builds_from_its_own_digest(self):
        for machines, digest in (
            (("aarch64", "arm64"), COMPLETE["LLAMA_DIGEST_ARM64"]),
            (("x86_64", "amd64"), COMPLETE["LLAMA_DIGEST_AMD64"]),
        ):
            for machine in machines:
                with self.subTest(machine=machine):
                    status, out, err = self.run_main("build-args", COMPLETE, "--arch", machine)
                    self.assertEqual(status, 0, err)
                    image = f"--build-arg=LLAMA_IMAGE=ghcr.io/ggml-org/llama.cpp@{digest}"
                    self.assertIn(image, out.splitlines())

    def test_a_build_needs_only_its_own_architectures_digest_and_all_needs_both(self):
        values = {**COMPLETE, "LLAMA_DIGEST_AMD64": pins.PLACEHOLDER}
        self.assertEqual(self.run_main("check", values, "--arch", "arm64")[0], 0)
        self.assertEqual(self.run_main("check", values, "--arch", "x86_64")[0], 1)
        self.assertEqual(self.run_main("check", values, "--all")[0], 1)
        self.assertEqual(self.run_main("check", COMPLETE, "--all")[0], 0)

    def test_an_architecture_with_no_pin_is_refused(self):
        status, out, err = self.run_main("build-args", COMPLETE, "--arch", "riscv64")
        self.assertEqual((status, out), (1, ""))
        self.assertIn("riscv64", err)

    def test_a_line_of_another_form_a_name_given_twice_and_an_unknown_pin_are_refused(self):
        for line in ("MODEL_FILE = x.gguf", "MODEL_FILE=again.gguf", "export A=1"):
            with self.subTest(line=line):
                self.file.write_text(pins_text(COMPLETE) + line + "\n", encoding="utf-8")
                with self.assertRaises(ValueError):
                    pins.read(self.file)
        status, _, err = self.run_main("check", {**COMPLETE, "MODEL_URL": "x"}, "--all")
        self.assertEqual(status, 1)
        self.assertIn("MODEL_URL", err)


class TheDockerfile(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.instructions = instructions(DOCKERFILE.read_text(encoding="utf-8"))
        froms = [i for i, line in enumerate(cls.instructions) if line.startswith("FROM ")]
        cls.head = cls.instructions[: froms[0]]
        cls.weights = cls.instructions[froms[0] : froms[1]]
        cls.final = cls.instructions[froms[1] :]
        cls.stages = [cls.instructions[i] for i in froms]

    def test_it_is_built_from_the_pinned_server_and_the_projects_python_alone(self):
        self.assertEqual(
            self.stages, ["FROM ${FETCH_IMAGE} AS weights", "FROM ${LLAMA_IMAGE} AS llm"]
        )
        app = (ROOT / "docker" / "Dockerfile").read_text(encoding="utf-8")
        python = re.search(r"^ARG PYTHON_IMAGE=(\S+@sha256:[0-9a-f]{64})$", app, re.M).group(1)
        # The server's image has no default: without the pins there is nothing to build from.
        self.assertEqual(self.head, [f"ARG FETCH_IMAGE={python}", "ARG LLAMA_IMAGE"])

    def test_its_arguments_are_the_ones_the_pins_give(self):
        declared = {line.split()[1] for line in self.weights + self.final if line[:4] == "ARG "}
        given = {arg.split("=")[1] for arg in pins.build_args(COMPLETE, "arm64")}
        self.assertEqual(declared, given)

    def test_the_weights_are_downloaded_in_their_stage_only(self):
        # The service is on an internal network: whatever it needs is in the image.
        self.assertFalse([line for line in self.instructions if line.startswith("ADD ")])
        steps = [line for line in self.weights if line.startswith("RUN ")]
        self.assertEqual(len(steps), 1)
        # The step's script is copied beside the directory that is handed on, not into it.
        self.assertEqual(
            [line for line in self.weights if line.startswith("COPY ")],
            [f"COPY fetch.py {FETCH_PLACE}"],
        )
        self.assertFalse([line for line in self.final if line.startswith("RUN ")])
        copies = [line for line in self.final if line.startswith("COPY ")]
        # Without --chown: root owns the file, and the service cannot write it.
        self.assertEqual(copies, ["COPY --from=weights /weights/ /models/"])

    def test_the_server_is_given_the_file_and_no_way_to_fetch_one(self):
        (line,) = [line for line in self.final if line.startswith("CMD ")]
        command = json.loads(line.removeprefix("CMD "))
        self.assertEqual(command[:2], ["--model", f"/models/{RECORDED['MODEL_FILE']}"])
        for flag in ("-hf", "-hfr", "--hf-repo", "-hff", "--hf-file", "-mu", "--model-url"):
            self.assertNotIn(flag, command)

    def test_the_server_is_started_as_the_adr_says(self):
        (line,) = [line for line in self.final if line.startswith("CMD ")]
        text = " ".join(json.loads(line.removeprefix("CMD ")))
        # As the spike ran it, and the port of ADR 0012, Section 1.
        self.assertIn(" --jinja -c 4096 -t 4", text)
        self.assertIn(" --host 0.0.0.0 --port 8080", text)
        # What ADR 0012, Section 5, asks to turn off, by the flags of the pinned build.
        self.assertIn(" --no-slots", text)
        self.assertIn(" --cache-ram 0", text)
        # No GPU.
        self.assertNotRegex(text, r"(^| )(-ngl|--gpu-layers|--n-gpu-layers)( |$)")

    def test_it_runs_as_the_stacks_user(self):
        users = [line for line in self.final if line.startswith("USER ")]
        self.assertEqual(users, ["USER 10001:10001"])

    def test_the_labels_name_both_licences_and_every_pin(self):
        (label,) = [line for line in self.final if line.startswith("LABEL ")]
        for wanted in (
            'org.opencontainers.image.licenses="${LLAMA_LICENSE} AND ${MODEL_LICENSE}"',
            'eoa.llm.server.licence="${LLAMA_LICENSE}"',
            'eoa.llm.model.licence="${MODEL_LICENSE}"',
            'eoa.llm.server.image="${LLAMA_IMAGE}"',
            'eoa.llm.server.build="${LLAMA_BUILD}"',
            'eoa.llm.model.repository="${MODEL_REPOSITORY}"',
            'eoa.llm.model.revision="${MODEL_REVISION}"',
            'eoa.llm.model.file="${MODEL_FILE}"',
            'eoa.llm.model.sha256="${MODEL_SHA256}"',
            'eoa.llm.model.size-bytes="${MODEL_SIZE_BYTES}"',
        ):
            with self.subTest(label=wanted):
                self.assertIn(wanted, label)


# Where the weights' stage puts docker/llm/fetch.py: outside the directory it hands on.
FETCH_PLACE = "/fetch.py"


def fetch_constant(name):
    return runpy.run_path(str(LLM / "fetch.py"))[name]


class Publisher:
    """An HTTP server with one file. `answers` says what the next requests get, one entry each;
    without an entry, a request gets what it asks for, whole. `asked` keeps their path and Range.

    The keys of an entry: `send`, close the connection after that many bytes; `stall`, then send
    nothing more and keep it open; `pause` and `pieces`, send in that many pieces with a pause
    before each; `whole`, ignore the Range; `start`, answer with the part from there; `other`,
    send other bytes; `status`, an error."""

    def __init__(self, data):
        self.data = data
        self.answers = []
        self.asked = []
        self.stopped = threading.Event()
        publisher = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                publisher.answer(self)

            def log_message(self, *args):
                pass

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.thread = threading.Thread(target=self.server.serve_forever)
        self.thread.start()

    def stop(self):
        self.stopped.set()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()

    def answer(self, request):
        asked = request.headers.get("Range")
        self.asked.append((request.path, asked))
        how = self.answers.pop(0) if self.answers else {}
        if "status" in how:
            request.send_error(how["status"])
            return
        start = 0
        if asked is not None and not how.get("whole"):
            start = how.get("start", int(re.fullmatch(r"bytes=(\d+)-", asked).group(1)))
            request.send_response(206)
            end = f"{len(self.data) - 1}/{len(self.data)}"
            request.send_header("Content-Range", f"bytes {start}-{end}")
        else:
            request.send_response(200)
        part = self.data[start:]
        if how.get("other"):
            part = bytes(len(part))
        request.send_header("Content-Length", str(len(part)))
        request.end_headers()
        part = part[: how.get("send", len(part))]
        size = -(-len(part) // how.get("pieces", 1))
        for at in range(0, len(part), size):
            self.stopped.wait(how.get("pause", 0))
            request.wfile.write(part[at : at + size])
            request.wfile.flush()
        if how.get("stall"):
            self.stopped.wait()


@unittest.skipUnless(
    sys.platform == "linux" and shutil.which("sha256sum"),
    "the step runs in a Linux stage, with coreutils' sha256sum and stat",
)
class TheDownloadStep(unittest.TestCase):
    """The weights stage's own RUN step, run by a shell, with docker/llm/fetch.py, against a
    server of this test that stands in for the publisher's. The stand-in `python` changes the
    host of the URL and shortens the wait and the timeout, and nothing else."""

    DATA = bytes(range(256)) * 1024
    SHORT_TIMEOUT = 1

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        (self.dir / "bin").mkdir()
        (self.dir / "work").mkdir()
        self.file = self.dir / "work" / COMPLETE["MODEL_FILE"]
        self.server = Publisher(self.DATA)
        self.addCleanup(self.server.stop)
        run = self.dir / "run.py"
        run.write_text(
            "import sys\n"
            f"sys.path.insert(0, {str(LLM)!r})\n"
            "sys.dont_write_bytecode = True\n"
            "import fetch\n"
            f"assert sys.argv[1] == {FETCH_PLACE!r}, sys.argv\n"
            f"fetch.WAIT_SECONDS, fetch.TIMEOUT_SECONDS = 0, {self.SHORT_TIMEOUT}\n"
            f"url = sys.argv[2].replace('https://huggingface.co', {self.server.url!r})\n"
            "assert url != sys.argv[2], url\n"
            "sys.exit(fetch.main([url, *sys.argv[3:]]))\n",
            encoding="utf-8",
        )
        stub = self.dir / "bin" / "python"
        stub.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{run}" "$@"\n', encoding="utf-8")
        stub.chmod(0o755)

    def run_step(self, **changed):
        lines = instructions(DOCKERFILE.read_text(encoding="utf-8"))
        (step,) = [line for line in lines if line.startswith("RUN ")]
        values = {
            **COMPLETE,
            "MODEL_SHA256": hashlib.sha256(self.DATA).hexdigest(),
            "MODEL_SIZE_BYTES": str(len(self.DATA)),
            **changed,
        }
        names = ("MODEL_REPOSITORY", "MODEL_REVISION", "MODEL_FILE")
        names += ("MODEL_SHA256", "MODEL_SIZE_BYTES")
        return subprocess.run(
            ["sh", "-c", step.removeprefix("RUN ")],
            cwd=self.dir / "work",
            env={
                "PATH": f"{self.dir / 'bin'}{os.pathsep}{os.environ['PATH']}",
                **{name: values[name] for name in names},
            },
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )

    def accepted(self, result):
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.file.read_bytes(), self.DATA)
        # The file alone goes on to the image: the final stage copies the directory.
        self.assertEqual(os.listdir(self.dir / "work"), [self.file.name])

    def test_the_pinned_file_passes_and_comes_from_the_pinned_snapshot(self):
        self.accepted(self.run_step())
        self.assertEqual(
            self.server.asked,
            [
                (
                    "/Qwen/Qwen2.5-3B-Instruct-GGUF/resolve/"
                    "7dabda4d13d513e3e842b20f0d435c732f172cbe/qwen2.5-3b-instruct-q4_k_m.gguf",
                    None,
                )
            ],
        )

    def test_another_file_fails_the_build(self):
        self.server.data = self.DATA[:-1] + b"z"
        result = self.run_step()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("FAILED", result.stdout)
        # The checksum is no failed download: nothing is asked for again.
        self.assertEqual(len(self.server.asked), 1)

    def test_another_size_fails_the_build(self):
        result = self.run_step(MODEL_SIZE_BYTES="6")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(f"is {len(self.DATA)} bytes, not the pinned 6", result.stderr)

    # --- a download that fails (ticket 5b.2, #188, AC5) -------------------------------------------

    def ranges(self):
        return [asked for _, asked in self.server.asked]

    def test_a_connection_closed_in_the_middle_is_resumed_where_it_stopped(self):
        self.server.answers = [{"send": 100_000}, {"send": 50_000}]
        result = self.run_step()
        self.accepted(result)
        self.assertEqual(self.ranges(), [None, "bytes=100000-", "bytes=150000-"])
        self.assertIn(f"try 1 of {fetch_constant('TRIES')} failed", result.stderr)

    def test_a_connection_that_stalls_is_given_up_and_resumed(self):
        self.server.answers = [{"send": 65_536, "stall": True}]
        self.accepted(self.run_step())
        self.assertEqual(self.ranges(), [None, "bytes=65536-"])

    def test_a_slow_connection_is_not_given_up(self):
        # Longer than the timeout in all, and never silent for as long.
        self.server.answers = [{"pause": self.SHORT_TIMEOUT / 4, "pieces": 8}]
        self.accepted(self.run_step())
        self.assertEqual(self.ranges(), [None])

    def test_a_server_that_ignores_the_range_gives_the_whole_file_and_never_a_joined_one(self):
        self.server.answers = [{"send": 100_000}, {"whole": True}]
        self.accepted(self.run_step())
        self.assertEqual(self.ranges(), [None, "bytes=100000-"])

    def test_another_part_than_the_one_asked_for_is_not_joined(self):
        self.server.answers = [{"send": 100_000}, {"start": 90_000}]
        self.accepted(self.run_step())
        self.assertEqual(self.ranges(), [None, "bytes=100000-", None])

    def test_an_error_of_the_server_is_tried_again(self):
        # 404 too: a registry that knew nothing of a pinned image for a moment is why #188 is.
        self.server.answers = [{"status": 503}, {"status": 404}]
        self.accepted(self.run_step())
        self.assertEqual(self.ranges(), [None] * 3)

    def test_a_range_the_server_cannot_satisfy_starts_the_file_again(self):
        self.server.answers = [{"send": 100_000}, {"status": 416}]
        self.accepted(self.run_step())
        self.assertEqual(self.ranges(), [None, "bytes=100000-", None])

    def test_a_resumed_file_with_another_checksum_is_refused(self):
        self.server.answers = [{"send": 100_000}, {"other": True}]
        result = self.run_step()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("FAILED", result.stdout)

    def test_a_download_that_always_fails_ends_after_the_stated_tries_and_says_what_to_do(self):
        tries = fetch_constant("TRIES")
        self.server.answers = [{"status": 503}] * (tries + 5)
        result = self.run_step()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(len(self.server.asked), tries)
        last = result.stderr.splitlines()[-1]
        for words in (
            self.file.name,
            f"{tries} tries",
            "check the network and run the same command again",
        ):
            self.assertIn(words, last)
        self.assertIn("503", result.stderr)
        self.assertNotIn("FAILED", result.stdout)

    def test_each_try_has_a_timeout_and_the_numbers_are_named_once(self):
        text = (LLM / "fetch.py").read_text(encoding="utf-8")
        for name in ("TRIES", "WAIT_SECONDS", "TIMEOUT_SECONDS"):
            with self.subTest(name):
                self.assertGreater(fetch_constant(name), 0)
                self.assertEqual(len(re.findall(rf"^{name} = ", text, re.M)), 1)

    def test_a_placeholder_or_no_checksum_fails_before_the_download(self):
        for value in (pins.PLACEHOLDER, ""):
            with self.subTest(value=value):
                result = self.run_step(MODEL_SHA256=value)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("make llm-image", result.stderr)
                self.assertEqual(self.server.asked, [])


class TheCopiesOfTheseTests(unittest.TestCase):
    """Another test may write Python's cache while a directory is copied (#296)."""

    def test_a_copy_of_the_repository_s_files_leaves_out_python_s_cache(self):
        tests = [*Path(__file__).parent.glob("test_*.py"), *(ROOT / "tests").rglob("test_*.py")]
        copies = [
            words
            for path in sorted(tests)
            for words in re.findall(
                r"shutil\.copytree\(\s*((?:ROOT|LLM|APP|RESULTS)\b.*)",
                path.read_text(encoding="utf-8"),
            )
        ]
        self.assertEqual(len(copies), 5, copies)
        self.assertEqual([each for each in copies if "ignore=NO_CACHE" not in each], [])


class TheMakeTargets(unittest.TestCase):
    """`make llm-image` and `make llm-pins` in a copy of the tree, against a stub `docker`."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "tree"
        (self.root / "docker").mkdir(parents=True)
        shutil.copy(ROOT / "Makefile", self.root / "Makefile")
        for name in ("pull.sh", "image_inputs.py"):
            shutil.copy2(ROOT / "docker" / name, self.root / "docker" / name)
        shutil.copytree(LLM, self.root / "docker" / "llm", ignore=NO_CACHE)
        self.log = Path(tmp.name) / "docker.log"
        bin_dir = Path(tmp.name) / "bin"
        bin_dir.mkdir()
        docker = bin_dir / "docker"
        # Its image store is empty: `image inspect` finds nothing (docker/tests/test_make.py has
        # the cases of docker/pull.sh).
        docker.write_text(
            '#!/bin/sh\nprintf "%s\\n" "$*" >> "$STUB_LOG"\n'
            'case "$*" in "image inspect "*) echo "No such image" >&2; exit 1 ;; esac\n'
            '[ "$*" != "${STUB_FAIL:-}" ]\n',
            encoding="utf-8",
        )
        docker.chmod(0o755)
        kept = {key: value for key, value in os.environ.items() if not key.startswith("EOA_")}
        self.env = {
            **kept,
            "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
            "STUB_LOG": str(self.log),
            "EOA_GIT_SHA": COMMIT,
        }

    def make(self, target, values, *variables):
        path = self.root / "docker" / "llm" / "pins.env"
        path.write_text(pins_text(values), encoding="utf-8")
        result = subprocess.run(
            ["make", "--no-print-directory", "-C", str(self.root), target, *variables],
            capture_output=True,
            text=True,
            env=self.env,
            check=False,
        )
        calls = self.log.read_text(encoding="utf-8").splitlines() if self.log.exists() else []
        return result, calls

    def test_without_buildx_nothing_is_built_and_the_plugin_is_named(self):
        self.env["STUB_FAIL"] = "buildx version"
        result, calls = self.make("llm-image", COMPLETE)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(calls, ["buildx version"])
        self.assertRegex(
            result.stderr, r"(?m)^llm-image: .*BuildKit.*`docker buildx version` failed.*README\.md"
        )

    def test_a_placeholder_stops_the_build_before_any_docker_command(self):
        result, calls = self.make("llm-image", {**COMPLETE, "MODEL_SHA256": pins.PLACEHOLDER})
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("pins: MODEL_SHA256 is not recorded", result.stderr)
        self.assertIn("shasum -a 256", result.stderr)
        self.assertEqual(calls, [])

    def test_with_every_pin_it_builds_eoa_llm_from_docker_llm_alone(self):
        result, calls = self.make("llm-image", COMPLETE)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls[0], "buildx version")
        self.assertEqual(len([call for call in calls if call.startswith("build ")]), 1, calls)
        machine = os.uname().machine
        words = calls[-1].split()
        self.assertEqual(words[0], "build")
        self.assertEqual(
            [word for word in words if word.startswith("--build-arg=")],
            pins.build_args(COMPLETE, machine),
        )
        self.assertTrue(
            calls[-1].endswith(f"-f docker/llm/Dockerfile -t eoa-llm:{COMMIT} docker/llm"), calls
        )

    def base_images(self):
        """The image the weights' stage is built on, then the server's, as the pins give it."""
        text = DOCKERFILE.read_text(encoding="utf-8")
        python = re.search(r"^ARG FETCH_IMAGE=(\S+)$", text, re.M).group(1)
        server = pins.build_args(COMPLETE, os.uname().machine)[0]
        return [python, server.removeprefix("--build-arg=LLAMA_IMAGE=")]

    def test_each_base_image_is_pulled_by_its_digest_before_the_build(self):
        # Ticket 5b.2 (#188), AC1: the server's reference is the pins file's, which this test
        # changes, and the other is the Dockerfile's.
        result, calls = self.make("llm-image", COMPLETE)
        self.assertEqual(result.returncode, 0, result.stderr)
        pulls = [call for call in calls if call.startswith("pull ")]
        self.assertEqual(pulls, [f"pull {image}" for image in self.base_images()])
        self.assertTrue(calls[-1].startswith("build "), calls)

    def test_a_server_image_that_cannot_be_pulled_stops_before_the_build(self):
        server = self.base_images()[1]
        self.env["STUB_FAIL"] = f"pull {server}"
        result, calls = self.make("llm-image", COMPLETE, "PULL_TRIES=2", "PULL_WAIT=0")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(calls.count(f"pull {server}"), 2)
        self.assertFalse([call for call in calls if call.startswith("build ")], calls)
        self.assertRegex(result.stderr, rf"(?m)^pull: {server} .* check the network")

    def test_llm_pins_checks_the_pins_of_both_architectures_and_builds_nothing(self):
        result, calls = self.make("llm-pins", COMPLETE)
        self.assertEqual((result.returncode, calls), (0, []), result.stderr)
        for name in ("LLAMA_DIGEST_AMD64", "LLAMA_DIGEST_ARM64"):
            with self.subTest(pin=name):
                result, calls = self.make("llm-pins", {**COMPLETE, name: pins.PLACEHOLDER})
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(name, result.stderr)
                self.assertEqual(calls, [])

    def recipe(self, target):
        return subprocess.run(
            ["make", "--no-print-directory", "-n", "-C", str(ROOT), target],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()

    def test_the_retention_check_runs_its_command(self):
        self.assertEqual(self.recipe("llm-retention"), "python3 experiments/model/retention.py")

    def test_no_gate_and_no_ci_job_needs_the_image_or_the_weights(self):
        # AC6. The evaluation is no gate either (AC5).
        texts = [path.read_text(encoding="utf-8") for path in (ROOT / ".github").rglob("*.yml")]
        texts.append((ROOT / ".agents" / "config.json").read_text(encoding="utf-8"))
        self.assertGreater(len(texts), 1)
        for text in texts:
            for word in (*TARGETS, "docker/llm", "eoa-llm"):
                self.assertNotIn(word, text)


class TheGuide(unittest.TestCase):
    """docs/testing.md, The Model Service: the maintainer's steps name what exists."""

    @classmethod
    def setUpClass(cls):
        guide = (ROOT / "docs" / "testing.md").read_text(encoding="utf-8")
        cls.text = section(guide, "The Model Service")

        cls.steps = cls.text.split("### The maintainer's steps\n")[1]
        cls.blocks = re.findall(r"^```sh\n(.*?)^```$", cls.steps, re.M | re.S)

    def test_it_names_each_target_and_the_pins_file(self):
        for target in TARGETS:
            self.assertIn(f"make {target}", self.text)
        self.assertIn("`docker/llm/pins.env`", self.text)

    def test_it_names_the_licences_as_read_with_what_the_models_requires(self):
        # AC1: the licences are named in docs/, as the pins and the labels name them.
        for wanted in (
            f"`{RECORDED['LLAMA_LICENSE']}`",
            f"`{RECORDED['MODEL_LICENSE']}`",
            "Copyright (c) 2023-2026 The ggml authors",
            "Qwen RESEARCH LICENSE AGREEMENT",
            '"FOR NON-COMMERCIAL PURPOSES ONLY"',
            '"for research or evaluation purposes only"',
            '"Qwen is licensed under the Qwen RESEARCH LICENSE AGREEMENT, Copyright (c) Alibaba'
            ' Cloud. All Rights Reserved."',
            "never pushed",
            "submission bundle",
        ):
            with self.subTest(wanted=wanted):
                self.assertIn(wanted, self.text)

    def test_the_licences_it_links_are_the_pinned_versions(self):
        commit = RECORDED["LLAMA_BUILD"].partition("-")[2]
        self.assertIn(f"https://github.com/ggml-org/llama.cpp/blob/{commit}/LICENSE", self.text)
        snapshot = f"{RECORDED['MODEL_REPOSITORY']}/blob/{RECORDED['MODEL_REVISION']}/LICENSE"
        self.assertIn(f"https://huggingface.co/{snapshot}", self.text)

    def test_nothing_is_left_as_recalled(self):
        for text in (self.text, DOCKERFILE.read_text(encoding="utf-8")):
            self.assertNotIn("recalled", text)

    def test_the_steps_are_in_order_and_hold_only_what_needs_a_build(self):
        self.assertEqual(len(self.blocks), 5)
        expected = (
            ("make llm-image", "make image"),
            ("docker network create --internal", ":8080/health"),
            ("/health", "make llm-eval-orders", "docker stats --no-stream"),
            ("make llm-retention", "docker logs eoa-llm-check", "grep -c"),
            ("experiments/model/results/",),
        )
        for number, wanted in enumerate(expected):
            places = [self.blocks[number].find(each) for each in wanted]
            with self.subTest(wanted=wanted):
                self.assertNotIn(-1, places)
                self.assertEqual(places, sorted(places))

    def test_the_steps_can_be_pasted_into_a_shell(self):
        for number, block in enumerate(self.blocks, 1):
            with self.subTest(step=number):
                # An interactive zsh takes `# ...` for arguments and `<name>` for a redirection.
                self.assertNotRegex(block, r"(?m)(^|\s)#")
                self.assertNotRegex(block, r"<[^>\n]*>")
                self.assertNotIn("\t", block)
                parsed = subprocess.run(
                    ["sh", "-n"], input=block, capture_output=True, text=True, check=False
                )
                self.assertEqual((parsed.returncode, parsed.stderr), (0, ""))
                for code in re.findall(r"-c '\n(.*?)'\n", block, re.S):
                    compile(code, f"step {number}", "exec")

    def test_each_run_takes_the_image_the_make_targets_tag_and_pulls_none(self):
        tag = 'TAG="$(git rev-parse --short=12 HEAD)"\n'
        for number, block in enumerate(self.blocks, 1):
            with self.subTest(step=number):
                if "$TAG" in block:
                    self.assertIn(tag, block)
                self.assertEqual(block.count("docker run "), block.count(" --pull never "))

    def test_the_marker_is_read_from_what_the_retention_check_prints(self):
        (line,) = re.findall(r"^MARKER=.*$", self.blocks[3], re.M)
        marker = "eoa0123456789abcdef"
        printed = (
            "python3 experiments/model/retention.py\n"
            "retention: /x/exactly-once-agents/experiments/model/results/retention-m-a-t.md\n"
            f"retention: search the log with: docker logs <container> 2>&1 | grep -c {marker}"
        )
        result = subprocess.run(
            ["sh", "-c", f'{line}\nprintf "%s" "$MARKER"'],
            env={"PATH": os.environ["PATH"], "REPORT": printed},
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertEqual(result.stdout, marker)


if __name__ == "__main__":
    unittest.main()
