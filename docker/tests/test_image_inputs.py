"""docker/image_inputs.py: an image of the shop is built only when what it is built from changed
(#246, AC2 and AC3). The files are changed in a copy of the tree, and `docker` is the stand-in.

Run: make docker-test
"""

from __future__ import annotations

import ast
import os
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

from test_app_make import AppStub
from test_makefile import ROOT

sys.path.insert(0, str(ROOT / "docker"))

import image_inputs

SCRIPT = ROOT / "docker" / "image_inputs.py"
# What the copy holds: the images' inputs that these tests change, and what is none.
COPIED = (
    "Makefile",
    "README.md",
    "pyproject.toml",
    "uv.lock",
    "docker/Dockerfile",
    "docker/Dockerfile.dockerignore",
    "docker/image_inputs.py",
    "docker/machine.sh",
    "docker/pull.sh",
    "docker/pgdg-ACCC4CF8.asc",
    "docker/llm/Dockerfile",
    "docker/llm/fetch.py",
    "docker/llm/pins.env",
    "docker/llm/pins.py",
    "docs/adr/README.md",
    "docs/testing.md",
    "experiments/matrix.yaml",
    "scripts/reproduce.sh",
    "src/eoa/app/__init__.py",
)
COMMIT = "0123456789abcdef0123456789abcdef01234567"


class Tree(AppStub):
    """A copy of the tree outside every checkout, and `make` in it."""

    def setUp(self) -> None:
        super().setUp()
        self.root = self.copy("tree")
        self.env.update(EOA_GIT_SHA=COMMIT, GIT_CEILING_DIRECTORIES=self.tmp.name)

    def copy(self, name: str) -> Path:
        root = Path(self.tmp.name) / name
        for each in COPIED:
            (root / each).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / each, root / each)
        (root / "src/eoa/app/link").symlink_to("__init__.py")
        return root

    def append(self, name: str, text: str = "# changed\n") -> None:
        with (self.root / name).open("a", encoding="utf-8") as file:
            file.write(text)

    def built(self, target: str = "build", fail: str = "", *variables: str, **env: str):
        """The images that `make <target>` built, and its result."""
        self.log.unlink(missing_ok=True)
        result, _ = self.app(target, fail, *variables, root=self.root, **env)
        builds = [call.split() for call in self.read("") if call.startswith("build ")]
        return [words[words.index("-t") + 1] for words in builds], result


class Fingerprints(Tree):
    def prints(self, root: Path) -> dict[str, str]:
        return {
            name: image_inputs.fingerprint(image, self.arguments(root, name), root)
            for name, image in image_inputs.IMAGES.items()
        }

    def arguments(self, root: Path, name: str) -> list[str]:
        if name == "app":
            return []
        command = [sys.executable, str(root / "docker/llm/pins.py"), "build-args"]
        return subprocess.run(command, capture_output=True, text=True, check=True).stdout.split()

    def changed(self, number: int, change) -> list[str]:
        root = self.copy(f"tree-{number}")
        before = self.prints(root)
        change(root)
        after = self.prints(root)
        return [name for name in before if before[name] != after[name]]

    def test_each_input_changes_the_images_it_belongs_to_and_no_other(self) -> None:
        def add(name, text="# changed\n"):
            def change(root):
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                with (root / name).open("a", encoding="utf-8") as file:
                    file.write(text)

            return change

        def replace(name, old, new):
            def change(root):
                text = (root / name).read_text(encoding="utf-8")
                self.assertIn(old, text)
                (root / name).write_text(text.replace(old, new), encoding="utf-8")

            return change

        def link(root):
            (root / "src/eoa/app/link").unlink()
            (root / "src/eoa/app/link").symlink_to("elsewhere.py")

        source = "src/eoa/app/__init__.py"
        for number, (what, change, images) in enumerate(
            (
                ("a changed file", add(source), ["app"]),
                ("a new file git does not know", add("src/eoa/app/new.py"), ["app"]),
                ("a removed file", lambda root: (root / source).unlink(), ["app"]),
                (
                    "a renamed file",
                    lambda root: (root / source).rename(root / "src/eoa/app/other.py"),
                    ["app"],
                ),
                ("a file's mode", lambda root: (root / source).chmod(0o755), ["app"]),
                ("a directory's mode", lambda root: (root / "src/eoa").chmod(0o700), ["app"]),
                ("an empty directory", lambda root: (root / "src/eoa/empty").mkdir(), ["app"]),
                ("a link's target", link, ["app"]),
                ("the locked packages", add("uv.lock"), ["app"]),
                ("an ADR, which the image holds", add("docs/adr/README.md"), ["app"]),
                (
                    "a pinned base image",
                    replace("docker/Dockerfile", "@sha256:5", "@sha256:6"),
                    ["app"],
                ),
                (
                    "an argument's default",
                    replace("docker/Dockerfile", "PG_MAJOR=17", "PG_MAJOR=18"),
                    ["app"],
                ),
                (
                    "the allowlist",
                    replace("docker/Dockerfile.dockerignore", "!src/\n", ""),
                    ["app"],
                ),
                # docker/ is in eoa-app whole, so what eoa-llm is built from belongs to both.
                ("the model's Dockerfile", add("docker/llm/Dockerfile"), ["app", "llm"]),
                ("the script that downloads", add("docker/llm/fetch.py"), ["app", "llm"]),
                (
                    "a pin of the model",
                    replace("docker/llm/pins.env", "MODEL_SIZE_BYTES=", "MODEL_SIZE_BYTES=1"),
                    ["app", "llm"],
                ),
                ("a comment beside the pins", add("docker/llm/pins.env"), ["app"]),
            )
        ):
            with self.subTest(what):
                self.assertEqual(self.changed(number, change), images)

    def test_what_no_image_is_built_from_changes_nothing(self) -> None:
        def write(name):
            def change(root):
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                with (root / name).open("a", encoding="utf-8") as file:
                    file.write("changed\n")

            return change

        def git(root):
            env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
            env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_SYSTEM=os.devnull)
            who = ["-c", "user.name=test", "-c", "user.email=test@example.invalid"]
            for command in (["init", "-q"], ["commit", "-q", "--allow-empty", "-m", "test"]):
                subprocess.run(["git", "-C", str(root), *who, *command], check=True, env=env)

        for number, (what, change) in enumerate(
            (
                ("a document", write("docs/testing.md")),
                ("the README", write("README.md")),
                ("the Makefile", write("Makefile")),
                ("the runs of the experiment", write("experiments/runs/p1/verdict.json")),
                ("Python's cache", write("src/eoa/app/__pycache__/x.cpython-312.pyc")),
                ("a compiled file alone", write("src/eoa/app/x.pyc")),
                ("a commit", git),
                ("a file's time", lambda root: os.utime(root / "uv.lock", (1, 1))),
            )
        ):
            with self.subTest(what):
                self.assertEqual(self.changed(number, change), [])

    def test_the_paths_are_those_of_the_allowlist(self) -> None:
        # The Dockerfile copies each allowed path by name (test_dockerfile.py), so an input that
        # one of the two files names is in the fingerprint.
        copied = image_inputs.copied((ROOT / "docker/Dockerfile").read_text(encoding="utf-8"))
        ignore = (ROOT / "docker/Dockerfile.dockerignore").read_text(encoding="utf-8")
        allowed = {line[1:] for line in ignore.splitlines() if line.startswith("!")}
        self.assertEqual({*copied} - {"uv.lock", "docker/pgdg-ACCC4CF8.asc"}, allowed)
        llm = (ROOT / "docker/llm/Dockerfile").read_text(encoding="utf-8")
        self.assertEqual(image_inputs.copied(llm), ["fetch.py"])

    def test_a_form_the_script_does_not_read_is_refused_and_never_left_out(self) -> None:
        for line in (
            "ADD src/ /app/",
            'COPY ["a file", "/app/"]',
            "COPY ${NAME} /app/",
            "RUN --mount=type=bind,source=src,target=/src make",
            "COPY <<EOF /app/file",
        ):
            with (
                self.subTest(line),
                self.assertRaisesRegex(image_inputs.StopError, "does not read"),
            ):
                image_inputs.copied(f"FROM x\n{line}\n")
        ignore = self.root / "docker/Dockerfile.dockerignore"
        ignore.write_text("[a-z]*\n", encoding="utf-8")
        with self.assertRaisesRegex(image_inputs.StopError, "does not read"):
            image_inputs.rules(ignore)

    def test_a_source_that_is_a_link_or_lies_below_one_is_refused(self) -> None:
        # Docker copies what such a link points to, whose changes the link's text does not show.
        for number, name in enumerate(("pyproject.toml", "src", "experiments", "scripts")):
            with self.subTest(name):
                root = self.copy(f"linked-{number}")
                (root / name).rename(root / "elsewhere")
                (root / name).symlink_to("elsewhere")
                with self.assertRaisesRegex(image_inputs.StopError, f"{name} is a link"):
                    self.prints(root)

    def inputs_while_it_goes(self, root: Path, name: str, looked_at: bool):
        """The inputs of eoa-app when `name` goes after it was listed: before the script looks at
        it, or right after."""
        real = Path.lstat

        def remove():
            shutil.rmtree(root / name) if (root / name).is_dir() else (root / name).unlink()

        def lstat(path):
            if path != root / name:
                return real(path)
            if not looked_at:
                remove()
            found = real(path)
            remove()
            return found

        with mock.patch.object(Path, "lstat", lstat):
            return image_inputs.inputs(image_inputs.IMAGES["app"], root)

    def test_a_path_that_the_rules_leave_out_may_go_while_it_is_read(self) -> None:
        # Python writes its cache in a file of another name first, and then renames it (#281).
        cache = "src/eoa/app/__pycache__"
        for number, (name, looked_at) in enumerate(
            ((f"{cache}/x.cpython-312.pyc.1234", False), (cache, False), (cache, True))
        ):
            with self.subTest(name, looked_at=looked_at):
                root = self.copy(f"tree-{number}")
                without = image_inputs.inputs(image_inputs.IMAGES["app"], root)
                (root / cache).mkdir()
                (root / cache / "x.cpython-312.pyc.1234").write_text("a cache", encoding="utf-8")
                self.assertEqual(self.inputs_while_it_goes(root, name, looked_at), without)
                self.assertFalse((root / name).exists())

    def test_an_input_that_goes_while_it_is_read_is_named(self) -> None:
        cases = [
            (name, looked_at)
            for name in ("src/eoa/app/__init__.py", "src/eoa/app", "src/eoa/app/link")
            for looked_at in (False, True)
        ]
        for number, (name, looked_at) in enumerate(cases):
            with self.subTest(name, looked_at=looked_at):
                root = self.copy(f"tree-{number}")
                with self.assertRaisesRegex(image_inputs.StopError, f"{name} went away"):
                    self.inputs_while_it_goes(root, name, looked_at)

    def test_a_later_line_lets_in_what_is_below_a_directory_that_is_left_out(self) -> None:
        ignore = self.root / "docker/Dockerfile.dockerignore"
        with ignore.open("a", encoding="utf-8") as file:
            file.write("src/eoa/app\n!src/eoa/app/__init__.py\n")
        found = image_inputs.inputs(image_inputs.IMAGES["app"], self.root)
        self.assertIn("src/eoa/app/__init__.py", found)
        self.assertNotIn("src/eoa/app", found)

    def test_no_source_is_a_link_today(self) -> None:
        for name, image in image_inputs.IMAGES.items():
            with self.subTest(name):
                self.assertGreater(len(image_inputs.inputs(image)), 0)


class TheCommit(Tree):
    """`image_inputs.py commit`, which `experiments/model/record_run.py` asks (#246)."""

    def setUp(self) -> None:
        super().setUp()
        self.git("init", "-q")
        self.git("add", "--all")
        self.git("commit", "-q", "-m", "test")
        # The copy is a checkout now, whose commit `make` reads itself.
        del self.env["EOA_GIT_SHA"]

    def git(self, *words: str) -> None:
        env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
        env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_SYSTEM=os.devnull)
        who = ["-c", "user.name=test", "-c", "user.email=test@example.invalid"]
        subprocess.run(["git", "-C", str(self.root), *who, *words], check=True, env=env)

    def commit(self) -> subprocess.CompletedProcess[str]:
        command = [sys.executable, str(self.root / "docker/image_inputs.py"), "commit"]
        return subprocess.run(command, capture_output=True, text=True, check=False)

    def test_it_prints_the_label_that_an_image_of_these_files_has(self) -> None:
        self.append("docs/testing.md", "What no image holds is not its business.\n")
        (self.root / "docs/new.md").write_text("Nor is this.\n", encoding="utf-8")
        said = self.commit()
        self.assertEqual(said.returncode, 0, said.stderr)
        self.built()
        labels = [
            word.removeprefix("--label=eoa.inputs=")
            for call in self.read("")
            for word in call.split()
            if word.startswith("--label=eoa.inputs=")
        ]
        self.assertEqual(said.stdout, "eoa-app {}\neoa-llm {}\n".format(*labels))

    def test_an_input_that_git_does_not_have_is_refused_also_when_git_ignores_it(self) -> None:
        exclude = self.root / ".git/info/exclude"
        exclude.write_text("ignored.py\n", encoding="utf-8")
        for name in ("src/eoa/app/new.py", "src/eoa/app/ignored.py", "tests/empty/"):
            with self.subTest(name):
                path = self.root / name
                if name.endswith("/"):
                    path.mkdir(parents=True)
                else:
                    path.write_text("", encoding="utf-8")
                said = self.commit()
                self.assertEqual((said.returncode, said.stdout), (1, ""))
                self.assertIn(name.strip("/"), said.stderr)
                if name.endswith("/"):
                    path.rmdir()
                    path.parent.rmdir()
                else:
                    path.unlink()
                self.assertEqual(self.commit().returncode, 0)


class Builds(Tree):
    BOTH = ("eoa-app:stub", "eoa-llm:stub")

    def test_the_first_build_makes_both_images_and_the_second_none(self) -> None:
        built, result = self.built()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(built, [*self.BOTH])
        for name in self.BOTH:
            said = f"build: {name} is built: Docker has no image of these files"
            self.assertIn(said, result.stderr.splitlines())
        built, result = self.built()
        self.assertEqual((built, result.returncode), ([], 0), result.stderr)
        for name in self.BOTH:
            said = f"build: {name} is up to date, nothing is built"
            self.assertIn(said, result.stderr.splitlines())

    def test_a_document_a_time_or_a_commit_starts_no_build(self) -> None:
        self.built()
        self.append("docs/testing.md", "One more line.\n")
        os.utime(self.root / "src/eoa/app/__init__.py", (1, 1))
        # Another commit is another tag: it is given to the same image.
        built, result = self.built("build", "", "EOA_TAG=next")
        self.assertEqual((built, result.returncode), ([], 0), result.stderr)
        tags = [call for call in self.read("") if call.startswith("tag ")]
        self.assertEqual([call.split()[-1] for call in tags], ["eoa-app:next", "eoa-llm:next"])
        # And the third time not even that.
        self.built("build", "", "EOA_TAG=next")
        self.assertEqual([call for call in self.read("") if call.startswith("tag ")], [])

    def test_a_change_builds_the_one_image_it_belongs_to_and_says_why(self) -> None:
        self.built()
        self.append("src/eoa/app/__init__.py")
        built, result = self.built()
        self.assertEqual(built, ["eoa-app:stub"])
        said = "build: eoa-app:stub is built: its files have changed"
        self.assertIn(said, result.stderr.splitlines())
        self.assertEqual(self.built()[0], [])

    def test_an_image_of_the_experiment_is_no_evidence_of_what_is_in_it(self) -> None:
        # `make image`, `make it` and the others build without the label.
        self.built("image")
        built, result = self.built()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(built, [*self.BOTH])
        self.assertIn("that image does not say what it was built from", result.stderr)

    def test_an_image_without_a_label_is_read_in_each_form_docker_may_give(self) -> None:
        for config, label in (
            ('{"User":"10001:10001"}', ""),
            ('{"Labels":null}', ""),
            ('{"Labels":{}}', ""),
            ('{"Labels":{"other":"x y"}}', ""),
            ("null", ""),
            ('{"Labels":{"eoa.inputs":"abc","other":"x y"}}', "abc"),
        ):
            said = f"a warning of the client\nsha256:1 {config}\n"
            with self.subTest(config), mock.patch.object(image_inputs, "docker", return_value=said):
                self.assertEqual(image_inputs.held("eoa-app:stub"), ("sha256:1", label))

    def test_a_file_that_changes_during_the_build_is_built_too(self) -> None:
        edited = str(self.root / "src/eoa/app/__init__.py")
        built, result = self.built(STUB_EDITS="1", STUB_EDITED=edited)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(built, ["eoa-app:stub", "eoa-app:stub", "eoa-llm:stub"])
        self.assertIn("its files changed during the build", result.stderr)
        self.assertEqual(self.built()[0], [])

    def test_files_that_change_during_every_build_end_it(self) -> None:
        edited = str(self.root / "src/eoa/app/__init__.py")
        built, result = self.built(STUB_EDITS="99", STUB_EDITED=edited)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(built, ["eoa-app:stub"] * image_inputs.BUILDS)

    def test_a_build_that_fails_ends_with_an_error_and_is_made_the_next_time(self) -> None:
        for fail in ("-t eoa-app:stub", "image ls", "image inspect --format {{.Id}}"):
            with self.subTest(fail):
                built, result = self.built("build", fail)
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn("eoa-llm:stub", built)
        self.assertEqual(self.built()[0], [*self.BOTH])

    def test_a_pin_that_is_missing_ends_it_before_the_model_is_built(self) -> None:
        self.append("docker/llm/pins.env", "UNKNOWN=1\n")
        built, result = self.built()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(built, ["eoa-app:stub"])
        self.assertIn("UNKNOWN", result.stderr)

    def test_what_the_shell_exports_changes_no_build(self) -> None:
        # AC9: another platform, or a builder that keeps the image out of Docker's store.
        exported = {
            "DOCKER_BUILDKIT": "0",
            "DOCKER_DEFAULT_PLATFORM": "linux/amd64",
            "BUILDX_BUILDER": "other",
        }
        self.built(**exported)
        self.assertEqual(self.read(".buildkit"), ["1|unset|unset"] * 2)


class TheScript(unittest.TestCase):
    def test_it_uses_no_syntax_newer_than_python_3_9(self) -> None:
        # What macOS has for `python3`.
        source = SCRIPT.read_text(encoding="utf-8")
        ast.parse(source, feature_version=(3, 9))
        self.assertIn("from __future__ import annotations\n", source)


if __name__ == "__main__":
    unittest.main()
