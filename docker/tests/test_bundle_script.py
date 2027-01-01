"""scripts/bundle.sh, which builds the submission (ticket 7.1, #19, AC2, AC4, AC5 and AC7).

The script runs for real on a Git repository made here of this checkout's own files, so what the
tests say of completeness and of the content check holds for the real tree. The documents another
ticket writes are stand-ins, and so are `make`, `docker` and `pdftotext`: no container is started
and no PDF is read. What only a real run shows, the released image and the real suites, is in the
maintainer's list on the pull request.

Text that the content check must find is put together from parts: this file is in the bundle too.

Run: make docker-test
"""

from __future__ import annotations

import bz2
import gzip
import hashlib
import io
import json
import lzma
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TAG = "v9.8.7"
NAME = "eoa-submission-9.8.7"
IMAGE = "ghcr.io/ntsrigaud/eoa-app@sha256:" + "b" * 64
PRIVATE = "Zebra-" + "Host-77"
# No student has this number.
NUMBER = "000-Made-Up-" + "000"
SUITES = ("unit-property-coverage", "integration", "docker")
# The report that was handed in, which the repository holds and no bundle takes from it (#312).
COMMITTED = "docs/submission/report.pdf"
# What the bundle takes from the commit.
COPIED = (
    ".github/workflows",
    "CHANGELOG.md",
    "CITATION.cff",
    "LICENSE",
    "Makefile",
    "README.md",
    "RESULTS.md",
    "deploy",
    "docker",
    "docs",
    "environment.yml",
    "experiments",
    "pyproject.toml",
    "scripts/bundle.sh",
    "scripts/reproduce.sh",
    "src",
    "tests",
    "tools",
    "uv.lock",
)
# The guide's items (docs/guide-traceability.md), each with paths a grader must find for it.
GUIDE = {
    "Program files": ("src/eoa/app", "src/eoa/effects", "docker/Dockerfile", "Makefile"),
    "Data files": (
        "experiments/results/SHA256SUMS",
        "experiments/matrix.yaml",
        "experiments/model/orders.json",
        "experiments/model/wishes.json",
        "experiments/model/results",
    ),
    "Any other resources needed to run your project": (
        "scripts/reproduce.sh",
        "deploy/compose.app.yaml",
        "docker/llm/Dockerfile",
        "docker/llm/pins.env",
        "COMMIT",
        "IMAGE",
    ),
    "Test cases and results": (
        "tests/unit",
        "tests/property",
        "tests/integration",
        "docker/tests",
        *(f"test-results/{suite}.txt" for suite in SUITES),
    ),
    # #23, AC7: whoever gets the files gets the text of their licence too.
    "Readme (or any other supplementary docs)": ("README.md", "docs/REPRODUCE.md", "LICENSE"),
    "Analysis/design documentation and final report (in PDF)": (
        "documents/report.pdf",
        "docs/submission/report.md",
        "docs/adr/README.md",
    ),
    "Demo video (≤ 10 min) about the goal(s),": ("video",),
}


def git(tree: Path, *args: str) -> str:
    settings = ("user.name=t", "user.email=t@example.test", "commit.gpgsign=false")
    options = [word for setting in settings for word in ("-c", setting)]
    done = subprocess.run(
        ["git", "-C", str(tree), *options, *args], capture_output=True, text=True, check=True
    )
    return done.stdout.strip()


class Bundle(unittest.TestCase):
    base: Path
    commit: str

    @classmethod
    def setUpClass(cls) -> None:
        cls.base = Path(tempfile.mkdtemp())
        cls.addClassCleanup(shutil.rmtree, cls.base)
        tree = cls.base / "tree"
        ignored = shutil.ignore_patterns("__pycache__", "out", "drafts", "tasks", "research")
        for name in COPIED:
            source, target = ROOT / name, tree / name
            target.parent.mkdir(parents=True, exist_ok=True)
            if source.is_dir():
                shutil.copytree(source, target, ignore=ignored)
            elif source.exists():
                shutil.copy(source, target)
        # In the submitted archive, where these tests can run too, the file is not there.
        if not (tree / COMMITTED).exists():
            (tree / COMMITTED).write_bytes(b"%PDF-1.7 the report\n")
        # What no grader needs, and must not be in the bundle.
        (tree / "AGENTS.md").write_text("for agents\n", encoding="utf-8")
        git(tree, "init", "-q")
        git(tree, "add", "--force", ".")
        git(tree, "commit", "-q", "-m", "one")
        git(tree, "tag", TAG)
        cls.commit = git(tree, "rev-parse", "HEAD")

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.tmp = Path(temporary.name)
        self.tree = self.base / "tree"
        self.here = self.tmp / "a place"
        self.bin = self.tmp / "bin"
        self.given = self.tmp / "given"
        for path in (self.here, self.bin, self.given / "results"):
            path.mkdir(parents=True)
        # A PDF's text is, for the stand-in, the PDF's own.
        self.program("pdftotext", 'cat "$1"')
        self.program("pdfinfo", "echo 'Pages: 12'")
        (self.given / "report.pdf").write_text(
            f"%PDF-1.7 the report\nA. Student ({NUMBER})\n", encoding="utf-8"
        )
        for suite in SUITES:
            self.results(suite)
        (self.given / "private").write_text(f"# a comment\n\n{PRIVATE}\n", encoding="utf-8")
        (self.given / "number").write_text(f"{NUMBER}\n", encoding="utf-8")
        self.env = os.environ | {"PATH": f"{self.bin}{os.pathsep}{os.environ['PATH']}"}
        self.options = {
            "--image": IMAGE,
            "--report": str(self.given / "report.pdf"),
            "--results": str(self.given / "results"),
            "--video": "https://video.example.org/watch",
            "--private": str(self.given / "private"),
            "--student-number": str(self.given / "number"),
        }
        self.out = self.here / "out" / NAME

    def program(self, name: str, body: str) -> None:
        (self.bin / name).write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
        (self.bin / name).chmod(0o755)

    def results(self, suite: str, **changed: str) -> None:
        head = {
            "Command": "make x",
            "Commit": self.commit,
            "Date": "2026-12-28T10:00:00Z",
            "Machine": "Linux aarch64",
            "Result": "passed",
        } | changed
        lines = [f"{name}: {value}\n" for name, value in head.items()]
        path = self.given / "results" / f"{suite}.txt"
        path.write_text("".join(lines) + "\n12 passed\n", encoding="utf-8")

    def bundle(self, *args: str, tree: Path | None = None) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["sh", str((tree or self.tree) / "scripts" / "bundle.sh"), *args],
            cwd=self.here,
            env=self.env,
            capture_output=True,
            text=True,
            check=False,
            stdin=subprocess.DEVNULL,
            timeout=100,
        )

    def build(self, *more: str, tree: Path | None = None) -> subprocess.CompletedProcess[str]:
        words = [word for pair in self.options.items() for word in pair]
        return self.bundle(TAG, *words, *more, tree=tree)

    def built(self, *more: str) -> str:
        done = self.build(*more)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        return done.stdout

    def refused(self, done: subprocess.CompletedProcess[str], *words: str) -> None:
        if done.returncode == 0:
            # A bundle that is there would fail the next subtest too, for another reason.
            shutil.rmtree(self.here / "out")
        self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
        for each in words:
            self.assertIn(each, done.stderr)
        # Nothing that looks like a bundle is left, whole or in part.
        out = self.here / "out"
        left = {path.name for path in out.iterdir()} if out.exists() else set()
        self.assertEqual(left - {".gitignore"}, set())

    def changed(self, path: str, held: str | bytes | Path) -> Path:
        """Another checkout whose commit, which has the tag, has this file too, or this link."""
        tree = Path(tempfile.mkdtemp(dir=self.tmp)) / "tree"
        shutil.copytree(self.tree, tree)
        (tree / path).parent.mkdir(parents=True, exist_ok=True)
        if isinstance(held, Path):
            (tree / path).symlink_to(held)
        else:
            (tree / path).write_bytes(held.encode() if isinstance(held, str) else held)
        git(tree, "add", "--force", path)
        git(tree, "commit", "-q", "-m", "two")
        git(tree, "tag", "--force", TAG)
        commit = git(tree, "rev-parse", "HEAD")
        for suite in SUITES:
            self.results(suite, Commit=commit)
        return tree


class TheBundle(Bundle):
    def test_ac2_it_is_a_directory_an_archive_and_the_sums_of_every_file(self) -> None:
        said = self.built()
        self.assertIn(f"out/{NAME}", said)
        sums = (self.out / "SHA256SUMS").read_text(encoding="utf-8").splitlines()
        listed = {line.split("  ", 1)[1]: line.split("  ", 1)[0] for line in sums}
        files = {str(p.relative_to(self.out)): p for p in self.out.rglob("*") if p.is_file()}
        self.assertEqual(set(listed), set(files) - {"SHA256SUMS"})
        for name, digest in listed.items():
            self.assertEqual(hashlib.sha256(files[name].read_bytes()).hexdigest(), digest, name)
        self.assertEqual(list(listed), sorted(listed))
        self.assertFalse((self.out / "images").exists())

    def test_ac2_the_archive_holds_the_directory_and_no_user_s_name(self) -> None:
        self.built()
        with tarfile.open(self.here / "out" / f"{NAME}.tar.gz") as archive:
            members = archive.getmembers()
        self.assertEqual({member.name.split("/")[0] for member in members}, {NAME})
        self.assertEqual({(m.uid, m.gid) for m in members}, {(0, 0)})
        self.assertLessEqual({name for m in members for name in (m.uname, m.gname)}, {"", "root"})
        self.assertFalse([m.name for m in members if m.mode & 0o022])
        held = {member.name for member in members if member.isfile()}
        files = {f"{NAME}/{p.relative_to(self.out)}" for p in self.out.rglob("*") if p.is_file()}
        self.assertEqual(held, files)

    def test_ac2_the_version_is_the_tag_s_and_the_files_are_the_commit_s(self) -> None:
        readme = self.tree / "README.md"
        text = readme.read_text(encoding="utf-8")
        self.addCleanup(readme.write_text, text, encoding="utf-8")
        readme.write_text("not committed\n", encoding="utf-8")
        self.built()
        self.assertNotIn("not committed", (self.out / "README.md").read_text(encoding="utf-8"))
        self.assertEqual((self.out / "COMMIT").read_text(encoding="utf-8"), self.commit + "\n")
        self.assertEqual((self.out / "IMAGE").read_text(encoding="utf-8"), IMAGE + "\n")

    def test_ac2_the_version_is_in_no_line_of_the_script(self) -> None:
        text = (ROOT / "scripts" / "bundle.sh").read_text(encoding="utf-8")
        self.assertNotRegex(text, r"\bv?\d+\.\d+\.\d+\b")

    def test_a_tag_that_is_not_there_needs_the_commit(self) -> None:
        words = [word for pair in self.options.items() for word in pair]
        self.refused(self.bundle("v9.9.9", *words), "there is no tag v9.9.9", "--commit")
        done = self.bundle("v9.9.9", *words, "--commit", self.commit)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertTrue((self.here / "out" / "eoa-submission-9.9.9" / "COMMIT").exists())

    def test_a_tag_of_another_commit_than_the_one_given_is_refused(self) -> None:
        tree = self.changed("docs/more.md", "more\n")
        self.refused(self.build("--commit", "HEAD~1", tree=tree), f"{TAG} names")

    def test_a_wrong_command_line_is_refused(self) -> None:
        for args in ((), ("a/b",), (TAG, "--other", "x"), (TAG, "--image"), ("tests", "x")):
            with self.subTest(args):
                self.refused(self.bundle(*args), "usage: sh scripts/bundle.sh")

    def test_a_bundle_that_is_there_is_never_overwritten(self) -> None:
        self.built()
        done = self.build()
        self.assertEqual(done.returncode, 2)
        self.assertIn("is there already", done.stderr)

    def test_the_agents_own_files_are_not_in_it(self) -> None:
        self.built()
        self.assertFalse((self.out / "AGENTS.md").exists())
        self.assertEqual({path.name for path in (self.out / "scripts").iterdir()}, {"reproduce.sh"})

    def test_ac6_the_script_in_it_knows_the_commit_without_git(self) -> None:
        self.built()
        done = subprocess.run(
            ["sh", str(self.out / "scripts" / "reproduce.sh"), "check"],
            cwd=self.here,
            env=self.env | {"PATH": f"{self.bin}{os.pathsep}/usr/bin:/bin"},
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertIn(f"commit: {self.commit}, from the file COMMIT", done.stdout)


class TheImages(Bundle):
    def archive(self, name: str, tag: str, architecture: str) -> None:
        directory = self.given / "images"
        directory.mkdir(exist_ok=True)
        config = json.dumps({"architecture": architecture, "os": "linux"}).encode()
        manifest = json.dumps([{"Config": "c.json", "RepoTags": [tag], "Layers": []}]).encode()
        with tarfile.open(directory / name, "w:gz") as archive:
            for member, data in (("c.json", config), ("manifest.json", manifest)):
                info = tarfile.TarInfo(member)
                info.size = len(data)
                archive.addfile(info, io.BytesIO(data))
        self.options["--images"] = str(directory)

    def test_ac2_with_images_both_archives_are_in_it(self) -> None:
        for each, prefix in (("arm64", ""), ("amd64", "docker.io/library/")):
            tag = f"{prefix}eoa-app:{self.commit[:12]}"
            self.archive(f"eoa-app-{each}.tar.gz", tag, each)
        # Their layers are not searched, and the maintainer is told so.
        named = r"not searched[^\n]*:\n(?:  .*\n)*  images/eoa-app-amd64\.tar\.gz"
        self.assertRegex(self.built(), named)
        self.assertEqual(
            {path.name for path in (self.out / "images").iterdir()},
            {"eoa-app-arm64.tar.gz", "eoa-app-amd64.tar.gz"},
        )
        sums = (self.out / "SHA256SUMS").read_text(encoding="utf-8")
        self.assertIn("  images/eoa-app-amd64.tar.gz\n", sums)
        self.assertIn("`images/", (self.out / "CONTENTS.md").read_text(encoding="utf-8"))

    def test_an_image_of_another_commit_or_machine_is_refused(self) -> None:
        right = f"eoa-app:{self.commit[:12]}"
        for tag, architecture in (("eoa-app:0123456789ab", "arm64"), (right, "amd64")):
            with self.subTest(tag=tag, architecture=architecture):
                self.archive("eoa-app-arm64.tar.gz", tag, architecture)
                self.refused(self.build(), "eoa-app-arm64.tar.gz")

    def test_ac7_no_other_image_goes_in(self) -> None:
        self.archive("eoa-app-arm64.tar.gz", f"eoa-app:{self.commit[:12]}", "arm64")
        (self.given / "images" / "eoa-llm-arm64.tar.gz").write_bytes(b"x")
        self.refused(self.build(), "only eoa-app-arm64.tar.gz and eoa-app-amd64.tar.gz go in")


class TheContents(Bundle):
    def test_ac4_contents_names_each_item_of_the_guide_with_paths_that_exist(self) -> None:
        self.built()
        text = (self.out / "CONTENTS.md").read_text(encoding="utf-8")
        sections = {part.splitlines()[0]: part for part in text.split("\n## ")[1:]}
        self.assertEqual(len(sections), len(GUIDE))
        for (item, paths), (title, part) in zip(GUIDE.items(), sections.items(), strict=True):
            with self.subTest(item):
                self.assertIn(f'"{item}"', title)
                named = re.findall(r"^\| `([^`]+)` \|", part, re.M)
                self.assertGreaterEqual({name.rstrip("/") for name in named}, set(paths))
                for name in named:
                    self.assertTrue((self.out / name).exists(), name)

    def test_ac4_the_items_are_the_ones_of_the_traceability_table(self) -> None:
        table = (ROOT / "docs" / "guide-traceability.md").read_text(encoding="utf-8")
        found = re.findall(r'^\| S\d \| "(.+?)" \|', table, re.M)
        self.assertEqual(found, list(GUIDE))

    def test_ac4_the_traceability_table_says_what_builds_the_bundle(self) -> None:
        # The bundle hands this table in, so it may not say that the bundle's parts are not there.
        table = (ROOT / "docs" / "guide-traceability.md").read_text(encoding="utf-8")
        rows = {row[2:4]: row for row in table.splitlines() if re.match(r"\| S\d ", row)}
        for number, path in {
            "S1": "`scripts/bundle.sh`",
            "S3": "`.github/workflows/release-image.yml`",
            "S4": "`sh scripts/bundle.sh tests`",
            "S5": "If You Have the Submitted Archive",
        }.items():
            with self.subTest(number):
                self.assertIn(path, rows[number])
                self.assertNotIn("#19", rows[number].partition("**Not yet**")[2])
        self.assertTrue("| Milestone M05, the submission |" in table, "the wrong milestone")

    def test_ac4_each_missing_file_is_named_and_all_at_once(self) -> None:
        for option in ("--report", "--results", "--video", "--image"):
            del self.options[option]
        self.refused(
            self.build(),
            "documents/report.pdf",
            *(f"test-results/{suite}.txt" for suite in SUITES),
            "video",
            "IMAGE",
        )

    def test_ac4_each_path_the_commit_lacks_is_named(self) -> None:
        tree = self.tmp / "less"
        shutil.copytree(self.tree, tree)
        gone = ("docs/submission/report.md", "experiments/model/orders.json", "CITATION.cff")
        git(tree, "rm", "-q", *gone)
        git(tree, "commit", "-q", "-m", "less")
        git(tree, "tag", "--force", TAG)
        del self.options["--results"]
        self.refused(self.build(tree=tree), *gone)

    def test_ac4_each_path_the_bundle_takes_from_the_commit_is_under_an_item(self) -> None:
        # So one that the commit lacks is named as missing, and not left out unsaid.
        text = (ROOT / "scripts" / "bundle.sh").read_text(encoding="utf-8")
        (taken,) = re.findall(r"^FROM_COMMIT='(.+)'$", text, re.M)
        listed = re.findall(r"^([\w./-]+)\|", text.partition("\nitems() {")[2], re.M)
        for path in taken.split():
            with self.subTest(path):
                self.assertTrue([each for each in listed if f"{each}/".startswith(f"{path}/")])

    def test_the_given_report_is_the_only_pdf_and_the_committed_one_stays_out(self) -> None:
        # #312, AC7: the repository's own copy is left out, and only that one.
        held = git(self.tree, "ls-tree", "-r", "--name-only", "HEAD", "docs/submission")
        self.assertIn(COMMITTED, held.splitlines())
        self.built()
        found = {str(path.relative_to(self.out)) for path in self.out.rglob("*.pdf")}
        self.assertEqual(found, {"documents/report.pdf"})
        self.assertEqual(
            (self.out / "documents" / "report.pdf").read_bytes(),
            (self.given / "report.pdf").read_bytes(),
        )
        self.assertTrue((self.out / "docs" / "submission" / "README.md").exists())
        self.assertNotIn(COMMITTED, (self.out / "CONTENTS.md").read_text(encoding="utf-8"))
        shutil.rmtree(self.here / "out")
        for path in ("docs/submission/slides.pdf", "docs/submission/old/report.pdf"):
            with self.subTest(path):
                tree = self.changed(path, b"%PDF-1.7 another\n")
                self.refused(self.build(tree=tree), path, "is a PDF that is not the report")

    def test_there_is_no_option_for_a_design_of_its_own(self) -> None:
        self.refused(self.build("--design", str(self.given / "report.pdf")), "is no option")

    def test_ac4_a_file_that_is_no_pdf_is_not_the_report(self) -> None:
        (self.given / "report.pdf").write_text("<html>\n", encoding="utf-8")
        self.refused(self.build(), "the file --report is no PDF")

    def test_ac4_the_video_is_a_file_or_its_place(self) -> None:
        self.built()
        (place,) = (self.out / "video").iterdir()
        self.assertIn("https://video.example.org/watch", place.read_text(encoding="utf-8"))
        shutil.rmtree(self.here / "out")
        (self.given / "take 3.mp4").write_bytes(b"\0\0\0\x18ftyp")
        self.options["--video"] = str(self.given / "take 3.mp4")
        self.built()
        self.assertEqual([p.name for p in (self.out / "video").iterdir()], ["demonstration.mp4"])

    def test_the_file_of_the_video_has_the_ending_of_a_video(self) -> None:
        for ending in ("MOV", "m4v", "WebM", "mkv"):
            with self.subTest(ending):
                shutil.rmtree(self.here / "out", ignore_errors=True)
                (self.given / f"take.{ending}").write_bytes(b"a video")
                self.options["--video"] = str(self.given / f"take.{ending}")
                self.built()
                (taken,) = (self.out / "video").iterdir()
                self.assertEqual(taken.name, f"demonstration.{ending.lower()}")
        shutil.rmtree(self.here / "out")
        for name in ("typed.txt", "take.mp4.typed", "typed.", "mp4"):
            with self.subTest(name):
                (self.given / name).write_bytes(b"a video")
                self.options["--video"] = str(self.given / name)
                done = self.build()
                self.refused(done, "--video", ".mp4, .mov, .m4v, .webm and .mkv")
                self.assertNotIn("typed", done.stdout + done.stderr)

    def test_ac3_the_readme_of_the_bundle_names_the_image_by_its_digest(self) -> None:
        self.built()
        text = (self.out / "README.md").read_text(encoding="utf-8")
        self.assertIn(f"`{IMAGE}`", text)
        self.assertNotIn("<!-- image digest -->", text)

    def test_an_image_without_its_digest_is_refused(self) -> None:
        self.options["--image"] = "ghcr.io/ntsrigaud/eoa-app:9.8.7"
        self.refused(self.build(), "by its digest")


class TheTestResults(Bundle):
    def test_ac5_results_of_another_commit_or_that_failed_are_refused(self) -> None:
        for changed, words in (
            ({"Commit": "0" * 40}, "integration.txt is of another commit"),
            ({"Result": "failed, status 2"}, "integration.txt does not say that they passed"),
            ({"Machine": ""}, "integration.txt does not name its machine"),
            ({"Date": ""}, "integration.txt does not name its date"),
        ):
            with self.subTest(words):
                self.results("integration", **changed)
                self.refused(self.build(), words)

    def checkout(self) -> Path:
        tree = self.tmp / "checkout"
        shutil.copytree(self.tree, tree)
        self.program("docker", "echo '8|16000000000|28.1.1'")
        self.program(
            "make",
            'echo "ran make $1 in $(pwd) as $HOME on $(uname -n)"\n[ "$1" != "$BROKEN" ]',
        )
        self.program("uname", '[ "$1" = -n ] && echo a-host-name || /usr/bin/uname "$@"')
        self.env |= {"HOME": str(self.tmp / "the home"), "BROKEN": "none"}
        return tree

    def written(self) -> dict[str, str]:
        directory = self.here / "out" / f"test-results-{self.commit[:12]}"
        return {path.stem: path.read_text(encoding="utf-8") for path in directory.iterdir()}

    def test_ac5_each_suite_is_run_and_written_with_commit_date_and_machine(self) -> None:
        done = self.bundle("tests", tree=self.checkout())
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        files = self.written()
        self.assertEqual(set(files), set(SUITES))
        for suite, target in zip(SUITES, ("gate-unit", "it", "docker-test"), strict=True):
            with self.subTest(suite):
                text = files[suite]
                self.assertIn(f"Command: make {target}\n", text)
                self.assertIn(f"Commit: {self.commit}\n", text)
                self.assertRegex(text, r"(?m)^Date: \d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
                self.assertRegex(text, r"(?m)^Machine: \w+ \w+, 8 CPUs, 16000 MB .*28\.1\.1$")
                self.assertIn("Result: passed\n", text)
                self.assertIn(f"ran make {target} in ", text)

    def test_ac5_the_commands_it_runs_are_the_makefile_s(self) -> None:
        text = (ROOT / "Makefile").read_text(encoding="utf-8")
        for target in ("gate-unit", "it", "docker-test"):
            self.assertRegex(text, rf"(?m)^{target}:")

    def test_ac5_what_it_writes_is_what_a_bundle_takes(self) -> None:
        self.bundle("tests", tree=self.checkout())
        self.options["--results"] = str(self.here / "out" / f"test-results-{self.commit[:12]}")
        self.built()

    def test_ac7_no_directory_and_no_name_of_the_machine_is_written(self) -> None:
        tree = self.checkout()
        self.bundle("tests", tree=tree)
        for text in self.written().values():
            self.assertNotIn(str(tree), text)
            self.assertNotIn(str(self.tmp / "the home"), text)
            self.assertNotIn("a-host-name", text)

    def test_ac5_a_suite_that_fails_is_written_so_and_the_others_still_run(self) -> None:
        tree = self.checkout()
        self.env["BROKEN"] = "it"
        done = self.bundle("tests", tree=tree)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        files = self.written()
        self.assertIn("Result: failed, status 1\n", files["integration"])
        self.assertIn("Result: passed\n", files["docker"])

    def test_ac5_a_tree_with_changes_has_no_commit_to_name(self) -> None:
        tree = self.checkout()
        (tree / "README.md").write_text("changed\n", encoding="utf-8")
        self.refused(self.bundle("tests", tree=tree), "changes that are not committed")


class TheContentCheck(Bundle):
    """AC7: what may not be in the bundle is looked for in the names and in the contents."""

    def test_ac7_each_thing_that_may_not_be_there_is_found_and_its_file_named(self) -> None:
        for path, text in {
            "docs/key.md": "-----BEGIN OPENSSH " + "PRIVATE KEY-----",
            "docs/token.md": "ghp" + "_" + "a1B2" * 9,
            "docs/password.md": "EOA_PG_PASSWORD=" + "0f" * 32,
            "docs/mail.md": "write to someone@" + "mail.example-company.com now",
            "docs/home.md": "it was in /home/" + "somebody/project",
            "docs/word.md": f"it ran on {PRIVATE.lower()}",
            "docs/model.md": "GGUF" + "x" * 1_100_000,
            "docs/model.gguf": "small",
            f"docs/{PRIVATE}.md": "its name alone",
        }.items():
            with self.subTest(path):
                done = self.build(tree=self.changed(path, text))
                # The file is named, but a private word is not repeated in a log.
                self.refused(done, "docs/" if PRIVATE in path else path)
                self.assertNotIn(PRIVATE.lower(), (done.stdout + done.stderr).lower())
                self.assertNotIn(text, done.stdout + done.stderr)

    def test_ac7_the_documents_and_the_results_are_searched_too(self) -> None:
        for path in (self.given / "report.pdf", self.given / "results" / "docker.txt"):
            with self.subTest(path.name):
                before = path.read_text(encoding="utf-8")
                path.write_text(f"{before}{PRIVATE}\n", encoding="utf-8")
                self.refused(self.build(), path.name)
                path.write_text(before, encoding="utf-8")

    def test_ac7_the_address_of_the_video_is_searched_too(self) -> None:
        for held in (PRIVATE, "someone@" + "mail.example-company.com"):
            with self.subTest(held):
                self.options["--video"] = f"https://video.example.org/watch?by={held}"
                done = self.build()
                self.refused(done, "video/PLACE.md")
                self.assertNotIn(held.lower(), (done.stdout + done.stderr).lower())

    def test_ac7_a_file_with_a_nul_or_an_invalid_byte_is_searched_too(self) -> None:
        path = self.given / "results" / "docker.txt"
        before = path.read_bytes()
        for held in (PRIVATE, "ghp" + "_" + "a1B2" * 9, "someone@" + "mail.example-company.com"):
            for name, data in {
                "a NUL": b"\0 " + held.encode() + b"\n",
                "an invalid byte": b"\xff\xfe\xe9 " + held.encode() + b"\n",
                "UTF-16": held.encode("utf-16"),
            }.items():
                with self.subTest(name, held=held):
                    path.write_bytes(before + data)
                    self.refused(self.build(), "test-results/docker.txt")

    def test_ac7_what_cannot_be_searched_is_refused_and_named(self) -> None:
        packed = io.BytesIO()
        with zipfile.ZipFile(packed, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("a.txt", PRIVATE)
        for path, held in {
            "docs/more.zip": packed.getvalue(),
            "docs/more.txt": gzip.compress(PRIVATE.encode()),
            "docs/more.bz2": bz2.compress(PRIVATE.encode()),
            "docs/more.xz": lzma.compress(PRIVATE.encode()),
            # The first bytes of a zstd file, which need hold no NUL.
            "docs/more.zst": b"\x28\xb5\x2f\xfd$",
            "docs/more.pdf": b"%PDF-1.7 not the report\n",
            "docs/link": Path("/etc/hostname"),
        }.items():
            with self.subTest(path):
                self.refused(self.build(tree=self.changed(path, held)), path, "cannot be searched")

    def test_ac7_the_author_and_title_of_a_pdf_are_searched_too(self) -> None:
        self.program("pdfinfo", f"echo 'Author: {PRIVATE}'")
        self.refused(self.build(), "documents/report.pdf")
        self.program("pdfinfo", "exit 3")
        self.refused(self.build(), "the file --report", "pdfinfo")

    def test_ac7_an_address_of_a_real_domain_is_no_example(self) -> None:
        for domain in ("test" + ".com", "example" + ".fr", "example.org" + ".uk"):
            with self.subTest(domain):
                tree = self.changed("docs/mail.md", f"write to someone@{domain} now")
                self.refused(self.build(tree=tree), "docs/mail.md")

    def test_ac7_the_list_may_have_blanks_and_the_line_ends_of_windows(self) -> None:
        for held in (f"{PRIVATE}\r\n", f"  {PRIVATE} \t\n", f"\ufeff{PRIVATE}\r\n\r\n"):
            with self.subTest(repr(held)):
                (self.given / "private").write_bytes(held.encode())
                tree = self.changed("docs/word.md", f"it ran on {PRIVATE}, then")
                self.refused(self.build(tree=tree), "docs/word.md")
        (self.given / "private").write_bytes(b"\r\n \r\n # nothing\r\n")
        self.refused(self.build(), "lists nothing")

    def test_ac7_a_pdf_without_text_is_refused(self) -> None:
        self.program("pdftotext", r"printf '\f\n'")
        self.refused(self.build(), "the file --report has no text")

    def test_ac7_a_picture_goes_in_searched_as_bytes_and_is_named_to_be_looked_at(self) -> None:
        picture = b"\x89PNG\r\n\x1a\n\0\0\0\x0dIHDR\0\0\0\x01"
        done = self.build(tree=self.changed("docs/a.png", picture))
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertRegex(done.stdout, r"not searched[^\n]*:\n(?:  .*\n)*  docs/a\.png")
        shutil.rmtree(self.here / "out")
        tree = self.changed("docs/a.png", picture + b"tEXtAuthor\0" + PRIVATE.encode())
        self.refused(self.build(tree=tree), "docs/a.png")

    def test_ac7_the_video_and_the_images_are_named_as_not_searched(self) -> None:
        # Without them, the screenshots of the application are all that is named (#245).
        shots = sorted(f"docs/app/{path.name}" for path in (ROOT / "docs/app").glob("*.png"))
        self.assertEqual(re.findall(r"^  (\S+)$", self.built(), re.M), shots)
        shutil.rmtree(self.here / "out")
        (self.given / "take.mp4").write_bytes(b"\0\0\0\x18ftyp")
        self.options["--video"] = str(self.given / "take.mp4")
        named = r"not searched[^\n]*:\n(?:  .*\n)*  video/demonstration\.mp4"
        self.assertRegex(self.built(), named)

    def test_ac7_without_the_list_or_the_reader_of_pdfs_nothing_is_built(self) -> None:
        (self.given / "private").write_text("# nothing yet\n", encoding="utf-8")
        self.refused(self.build(), "--private")
        del self.options["--private"]
        self.refused(self.build(), "--private")
        self.program("pdftotext", "exit 3")
        self.options["--private"] = str(self.given / "private")
        (self.given / "private").write_text(f"{PRIVATE}\n", encoding="utf-8")
        self.refused(self.build(), "pdftotext")

    def test_ac7_the_list_itself_is_never_in_the_bundle(self) -> None:
        self.built()
        for path in self.out.rglob("*"):
            if path.is_file():
                self.assertNotIn(PRIVATE.encode(), path.read_bytes(), path.name)


class TheStudentNumber(Bundle):
    """#20, AC6: the number on the title page of the report's PDF, and nowhere else."""

    def said(self, done: subprocess.CompletedProcess[str]) -> str:
        """Everything the script printed, which never holds the number."""
        printed = done.stdout + done.stderr
        self.assertNotIn(NUMBER.lower(), printed.lower())
        return printed

    def test_ac6_it_is_in_the_report_s_pdf_alone(self) -> None:
        done = self.build()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.said(done)
        held = {
            str(path.relative_to(self.out))
            for path in self.out.rglob("*")
            if path.is_file() and NUMBER.encode() in path.read_bytes()
        }
        self.assertEqual(held, {"documents/report.pdf"})

    def test_ac6_any_other_file_that_holds_it_is_named(self) -> None:
        for path, held in {
            "docs/submission/report.md": f"author: A. Student ({NUMBER})\n",
            "docs/more.md": f"it is {NUMBER.lower()}, then\n",
            "docs/wide.txt": NUMBER.encode("utf-16"),
        }.items():
            with self.subTest(path):
                done = self.build(tree=self.changed(path, held))
                self.refused(done, f"{path}: holds the student number")
                self.said(done)
        with self.subTest("a name"):
            done = self.build(tree=self.changed(f"docs/{NUMBER}.md", "its name alone"))
            self.refused(done, "docs/: has a file or directory whose name holds the student number")
            self.said(done)

    def test_ac6_the_results_and_the_address_of_the_video_are_searched_too(self) -> None:
        self.options["--video"] = f"https://video.example.org/{NUMBER}"
        done = self.build()
        self.refused(done, "video/PLACE.md: holds the student number")
        self.said(done)
        self.options["--video"] = "https://video.example.org/watch"
        path = self.given / "results" / "docker.txt"
        path.write_text(f"{path.read_text(encoding='utf-8')}{NUMBER}\n", encoding="utf-8")
        done = self.build()
        self.refused(done, "test-results/docker.txt: holds the student number")
        self.said(done)

    def test_ac6_what_is_private_is_still_refused_in_the_pdf(self) -> None:
        path = self.given / "report.pdf"
        path.write_text(f"{path.read_text(encoding='utf-8')}{PRIVATE}\n", encoding="utf-8")
        self.refused(self.build(), "documents/report.pdf: holds a private word")

    def test_ac6_without_the_number_nothing_is_built(self) -> None:
        # The number typed in place of its file is not repeated either.
        self.options["--student-number"] = NUMBER
        done = self.build()
        self.refused(done, "give --student-number <file>")
        self.said(done)
        for held in ("", "# nothing yet\n", f"{NUMBER}\n{NUMBER}-2\n"):
            with self.subTest(held):
                (self.given / "number").write_text(held, encoding="utf-8")
                self.options["--student-number"] = str(self.given / "number")
                done = self.build()
                self.refused(done, "must hold one line, the number")
                self.said(done)
        del self.options["--student-number"]
        self.refused(self.build(), "give --student-number <file>")

    def test_ac6_a_number_typed_behind_an_equals_sign_is_not_repeated(self) -> None:
        for option, reason in (
            ("--student-number", "--student-number needs a value, as a word of its own"),
            ("--number", "is no option"),
        ):
            typed = f"{option}={NUMBER}=1"
            for words in ([typed], [typed, "--image", IMAGE]):
                with self.subTest(words=len(words), option=option):
                    done = self.bundle(TAG, *words)
                    self.refused(done, reason)
                    self.said(done)

    def test_ac6_a_number_typed_without_the_blank_before_it_is_not_repeated(self) -> None:
        for option in self.options:
            typed = f"{option}{NUMBER}"
            for words in ([typed], [typed, "--image", IMAGE], [f"{typed}=1"]):
                with self.subTest(words=words):
                    done = self.bundle(TAG, *words)
                    self.refused(done, "is no option", "usage: sh scripts/bundle.sh")
                    self.said(done)

    def test_ac6_a_number_typed_in_place_of_the_tag_is_not_repeated(self) -> None:
        words = [word for pair in self.options.items() for word in pair]
        for typed in (NUMBER, f"m{NUMBER}", f"v{NUMBER[3:]}"):
            for more in ([], ["--commit", self.commit]):
                with self.subTest(typed, more=len(more)):
                    done = self.bundle(typed, *words, *more)
                    self.refused(done, "the first argument is the tag of the version")
                    self.said(done)

    def test_ac6_a_number_typed_as_the_value_of_another_option_is_not_repeated(self) -> None:
        given = dict(self.options)
        for option in (*given, "--images", "--commit"):
            with self.subTest(option):
                self.options = given | {option: NUMBER}
                done = self.build()
                self.refused(done, option)
                self.said(done)

    def test_ac6_a_number_in_the_name_of_a_given_file_is_not_repeated(self) -> None:
        given = dict(self.options)
        for option, held, reason in (
            ("--report", "no pdf", "is no PDF"),
            ("--video", "a video", "has none of the endings"),
            ("--private", "# nothing", "lists nothing"),
            ("--images", "", "there is no image"),
            ("--images", "a file", "only eoa-app-arm64.tar.gz"),
            ("--report", f"%PDF- {NUMBER}", "pdfinfo"),
        ):
            with self.subTest(option, held=held):
                path = Path(tempfile.mkdtemp(dir=self.given)) / NUMBER
                if option == "--images":
                    path.mkdir()
                if held:
                    (path / NUMBER if path.is_dir() else path).write_text(held, encoding="utf-8")
                if reason == "pdfinfo":
                    self.program("pdfinfo", 'echo "$1" >&2; exit 1')
                self.options = given | {option: str(path)}
                done = self.build()
                self.refused(done, option, reason)
                self.said(done)

    @unittest.skipIf(os.geteuid() == 0, "root reads every file")
    def test_ac6_a_number_in_the_name_of_a_file_that_cannot_be_read_is_not_repeated(self) -> None:
        given = dict(self.options)
        for option in ("--report", "--video", "--private", "--student-number"):
            with self.subTest(option):
                path = Path(tempfile.mkdtemp(dir=self.given)) / f"{NUMBER}.mp4"
                path.write_text("%PDF-", encoding="utf-8")
                path.chmod(0)
                self.options = given | {option: str(path)}
                done = self.build()
                self.refused(done, option)
                self.said(done)

    def test_ac6_a_number_typed_as_a_word_of_its_own_is_not_repeated(self) -> None:
        for words in ([NUMBER], [NUMBER, "--image", IMAGE], ["--image", IMAGE, NUMBER, "x"]):
            with self.subTest(words=len(words)):
                done = self.bundle(TAG, *words)
                self.refused(done, "is no option", "usage: sh scripts/bundle.sh")
                self.said(done)

    def test_ac6_its_file_may_have_blanks_and_the_line_ends_of_windows(self) -> None:
        (self.given / "number").write_bytes(f"\ufeff {NUMBER} \t\r\n\r\n".encode())
        self.built()

    def test_ac6_a_number_the_pdf_does_not_show_is_refused(self) -> None:
        # A number with a wrong digit would be looked for, and the right one be found nowhere.
        (self.given / "report.pdf").write_text("%PDF-1.7 the report\n", encoding="utf-8")
        done = self.build()
        self.refused(done, "documents/report.pdf does not show the student number")
        self.said(done)

    def test_ac6_a_number_that_is_in_the_private_list_too_is_refused(self) -> None:
        # It would be refused in the report, with a reason that does not lead to the list.
        (self.given / "private").write_text(f"{PRIVATE}\n{NUMBER}\n", encoding="utf-8")
        done = self.build()
        self.refused(done, "--private", "take the student number out of it")
        self.said(done)


if __name__ == "__main__":
    unittest.main()
