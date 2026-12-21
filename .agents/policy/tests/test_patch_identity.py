"""Tests for scripts/lib/patch_identity.py: do two heads of a pull request carry the same change?

Every test builds a real temporary git repository: patch identity is what `git patch-id` says
about real diffs, so a fake runner would test nothing.

Run: python3 -m unittest discover -s .agents/policy/tests -v
"""
import os
import subprocess
import sys
import unittest
from pathlib import Path

from script_harness import QUIET_GIT, copy_of_fixture

REPO_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO_ROOT / "scripts"))

from lib import patch_identity  # noqa: E402

GIT_ENV = {"GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "test@example.com",
           "GIT_COMMITTER_NAME": "Test", "GIT_COMMITTER_EMAIL": "test@example.com",
           "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", **QUIET_GIT}


class Repo:
    """A throwaway repository with a `base` branch and a `ticket` branch on top of it."""

    def __init__(self, path, create=True):
        self.path = Path(path)
        if create:
            self.start()

    def start(self):
        self.git("init", "-q", "-b", "base")
        self.write("app.py", "def one():\n    return 1\n")
        self.write("README.md", "Readme\n")
        self.commit("chore: start")

    def git(self, *args):
        result = subprocess.run(["git", *args], cwd=self.path, capture_output=True, text=True,
                                env={**os.environ, **GIT_ENV}, check=True, timeout=30)
        return result.stdout.strip()

    def write(self, name, text):
        (self.path / name).write_text(text)
        self.git("add", name)

    def commit(self, message):
        self.git("commit", "-q", "-m", message)
        return self.git("rev-parse", "HEAD")


class PatchIdentityTest(unittest.TestCase):
    def setUp(self):
        # The repository below is built once per class and copied for each test.
        self.repo = Repo(copy_of_fixture(self, self.build), create=False)
        self.reviewed = self.repo.git("rev-parse", "ticket")

    def build(self, path):
        self.repo = Repo(path)
        self.repo.git("switch", "-q", "-c", "ticket")
        self.repo.write("app.py", "def one():\n    return 1\n\n\ndef two():\n    return 2\n")
        self.reviewed = self.repo.commit("feat(app): add two")
        # Another ticket merges into the base after the review.
        self.repo.git("switch", "-q", "base")
        self.repo.write("README.md", "Readme\n\nMore.\n")
        self.repo.commit("docs(readme): say more")

    def identical(self, earlier, current, base="base"):
        return patch_identity.identical_patch(base, earlier, current, cwd=self.repo.path)

    def rebased(self):
        self.repo.git("switch", "-q", "-c", "rebased", self.reviewed)
        self.repo.git("rebase", "-q", "base")
        return self.repo.git("rev-parse", "HEAD")

    def test_a_rebase_onto_a_moved_base_carries_the_same_patch(self):
        current = self.rebased()
        self.assertNotEqual(current, self.reviewed)
        self.assertTrue(self.identical(self.reviewed, current))

    def test_a_changed_line_is_a_different_patch(self):
        self.rebased()
        self.repo.write("app.py", "def one():\n    return 1\n\n\ndef two():\n    return 3\n")
        current = self.repo.commit("fix(app): return three")
        self.assertFalse(self.identical(self.reviewed, current))

    def test_a_whitespace_only_change_is_a_different_patch(self):
        # Indentation is meaning in Python, YAML, and Makefiles: a reviewed line moved in or
        # out of a block, a tab turned into spaces, or a trailing space is not the reviewed code.
        reviewed_text = "def one():\n    return 1\n\n\ndef two():\n    return 2\n"
        for name, text in (
            ("re-indent", reviewed_text.replace("    return 2", "        return 2")),
            ("tab for spaces", reviewed_text.replace("    return 2", "\treturn 2")),
            ("trailing space", reviewed_text.replace("return 2\n", "return 2 \n")),
        ):
            with self.subTest(case=name):
                self.repo.git("switch", "-q", "-C", "changed", self.reviewed)
                self.repo.git("rebase", "-q", "base")
                self.repo.write("app.py", text)
                current = self.repo.commit(f"style(app): {name}")
                self.assertFalse(self.identical(self.reviewed, current))

    def test_a_mode_only_change_is_a_different_patch(self):
        # `chmod +x` changes no line, only the `old mode` and `new mode` header lines.
        self.rebased()
        (self.repo.path / "app.py").chmod(0o755)
        self.repo.git("add", "app.py")
        current = self.repo.commit("chore(app): make it executable")
        self.assertFalse(self.identical(self.reviewed, current))

    def test_an_added_empty_file_is_a_different_patch(self):
        # An empty file has no content line, only its `new file mode` header lines.
        self.rebased()
        self.repo.write("empty.txt", "")
        current = self.repo.commit("chore(app): add an empty file")
        self.assertFalse(self.identical(self.reviewed, current))

    def test_an_indented_and_an_unindented_hunk_differ(self):
        # The reviewer's case: `+    z()` inside a block and `+z()` at top level.
        self.repo.git("switch", "-q", "-c", "indented", "base")
        self.repo.write("app.py", "def one():\n    return 1\n    z()\n")
        indented = self.repo.commit("feat(app): call z in one")
        self.repo.git("switch", "-q", "-c", "top-level", "base")
        self.repo.write("app.py", "def one():\n    return 1\nz()\n")
        top_level = self.repo.commit("feat(app): call z at import")
        self.assertFalse(self.identical(indented, top_level))

    def test_the_diff_ignores_local_diff_configuration(self):
        # A textconv driver or an external diff would hand patch-id a lossy diff: this driver
        # drops every digit, so `return 2` and `return 3` would look the same.
        self.repo.git("config", "diff.lossy.textconv", "tr -d 0-9 <")
        self.repo.git("config", "diff.external", "true")
        (self.repo.path / ".git" / "info" / "attributes").write_text("*.py diff=lossy\n")
        self.rebased()
        self.repo.write("app.py", "def one():\n    return 1\n\n\ndef two():\n    return 3\n")
        current = self.repo.commit("fix(app): return three")
        self.assertFalse(self.identical(self.reviewed, current))

    def test_a_binary_change_is_compared_by_its_content(self):
        self.repo.git("switch", "-q", "-c", "blob-a", "base")
        (self.repo.path / "logo.bin").write_bytes(b"\x00\x01binary-a")
        self.repo.git("add", "logo.bin")
        first = self.repo.commit("feat(logo): add a")
        self.repo.git("switch", "-q", "-c", "blob-b", "base")
        (self.repo.path / "logo.bin").write_bytes(b"\x00\x01binary-b")
        self.repo.git("add", "logo.bin")
        second = self.repo.commit("feat(logo): add b")
        self.assertFalse(self.identical(first, second))

    def test_a_text_file_marked_binary_is_compared_by_its_content(self):
        (self.repo.path / ".git" / "info" / "attributes").write_text("*.py -diff\n")
        self.rebased()
        self.repo.write("app.py", "def one():\n    return 1\n\n\ndef two():\n    return 3\n")
        current = self.repo.commit("fix(app): return three")
        self.assertFalse(self.identical(self.reviewed, current))

    def test_a_git_error_is_not_identical(self):
        current = self.rebased()
        self.assertFalse(self.identical(self.reviewed, current, base="no-such-branch"))
        self.assertFalse(self.identical("0" * 40, current))
        self.assertFalse(patch_identity.identical_patch("base", self.reviewed, current,
                                                        cwd=self.repo.path / "missing"))

    def test_an_empty_diff_is_not_identical(self):
        tip = self.repo.git("rev-parse", "base")
        self.assertFalse(self.identical(tip, tip))

    def test_patch_id_names_the_change(self):
        current = self.rebased()
        first = patch_identity.patch_id("base", self.reviewed, cwd=self.repo.path)
        self.assertRegex(first, r"^[0-9a-f]{40}$")
        self.assertEqual(first, patch_identity.patch_id("base", current, cwd=self.repo.path))

    def test_the_comparison_itself_is_pure(self):
        self.assertTrue(patch_identity.same_patch("ab" * 20, "ab" * 20))
        self.assertFalse(patch_identity.same_patch("ab" * 20, "cd" * 20))
        self.assertFalse(patch_identity.same_patch(None, None))
        self.assertFalse(patch_identity.same_patch("", ""))


# Every diff.* and core.* key that changes which paths or lines a `git diff` of two commits
# shows, or how its headers read. The comparison must give the same answer under all of them.
DIFF_CONFIG = (
    ("diff.relative", "true"), ("diff.noprefix", "true"), ("diff.mnemonicPrefix", "true"),
    ("diff.srcPrefix", "x/"), ("diff.dstPrefix", "y/"), ("core.quotePath", "false"),
    ("diff.orderFile", ".git/order.txt"), ("diff.renames", "copies"), ("diff.renameLimit", "1"),
    ("diff.algorithm", "patience"), ("diff.indentHeuristic", "false"), ("diff.context", "0"),
    ("diff.interHunkContext", "9"), ("diff.suppressBlankEmpty", "true"),
    ("diff.submodule", "log"), ("diff.ignoreSubmodules", "all"), ("core.abbrev", "7"),
)


class ConfigurationTest(unittest.TestCase):
    """Repository configuration, the working directory, and replace refs change nothing."""

    def setUp(self):
        # The repository below is built once per class and copied for each test.
        self.repo = Repo(copy_of_fixture(self, self.build), create=False)

    def build(self, path):
        self.repo = Repo(path)
        (self.repo.path / "sub").mkdir()
        self.repo.write("sub/mod.py", "VALUE = 1\n")
        self.repo.git("update-index", "--add", "--cacheinfo", f"160000,{'1' * 40},vendor/lib")
        self.repo.commit("chore: add a module and a submodule")
        # diff.orderFile names this file; git refuses every diff when it is missing.
        (self.repo.path / ".git" / "order.txt").write_text("sub/*\n")

    def head(self, branch, files=(), gitlink=None, start="base"):
        """A commit on `branch` from `start` that writes `files` and points vendor/lib."""
        self.repo.git("switch", "-q", "-C", branch, start)
        for name, text in files:
            self.repo.write(name, text)
        if gitlink:
            self.repo.git("update-index", "--cacheinfo", f"160000,{gitlink},vendor/lib")
        return self.repo.commit(f"feat: {branch}")

    def configure(self, pairs):
        for key, value in pairs:
            self.repo.git("config", key, value)

    def identical(self, earlier, current, cwd=None):
        return patch_identity.identical_patch("base", earlier, current, cwd=cwd or self.repo.path)

    def test_a_change_outside_the_working_directory_counts_under_diff_relative(self):
        self.configure([("diff.relative", "true")])
        module = ("sub/mod.py", "VALUE = 2\n")
        reviewed = self.head("reviewed", [module])
        current = self.head("current", [module, ("app.py", "def one():\n    return 9\n")])
        self.assertFalse(self.identical(reviewed, current, cwd=self.repo.path / "sub"))

    def test_a_submodule_pointer_change_counts_under_any_submodule_config(self):
        module = ("sub/mod.py", "VALUE = 2\n")
        for pairs in ([("diff.submodule", "log")], [("diff.ignoreSubmodules", "all")],
                      [("diff.submodule", "diff")]):
            with self.subTest(config=pairs):
                self.configure(pairs)
                reviewed = self.head("reviewed", [module], gitlink="2" * 40)
                current = self.head("current", [module], gitlink="3" * 40)
                self.assertFalse(self.identical(reviewed, current))
                self.repo.git("config", "--unset", pairs[0][0])

    def test_a_submodule_pointer_alone_is_a_change(self):
        reviewed = self.head("reviewed", gitlink="2" * 40)
        current = self.head("current", gitlink="3" * 40)
        self.assertFalse(self.identical(reviewed, current))

    def test_a_replace_ref_cannot_stand_in_for_the_current_head(self):
        reviewed = self.head("reviewed", [("sub/mod.py", "VALUE = 2\n")])
        current = self.head("current", [("sub/mod.py", "VALUE = 3\n")])
        self.repo.git("replace", current, reviewed)
        self.assertFalse(self.identical(reviewed, current))

    def test_the_patch_id_does_not_depend_on_configuration_or_directory(self):
        files = [("sub/mod.py", "VALUE = 2\n\n\nOTHER = 1\n"), ("app.py", "def one():\n    x()\n"),
                 ("a bé.txt", "spaced\n")]
        reviewed = self.head("reviewed", files, gitlink="2" * 40)
        self.repo.git("mv", "README.md", "READ.md")
        moved = self.repo.commit("docs(readme): rename")
        clean = patch_identity.patch_id("base", moved, cwd=self.repo.path)
        self.configure(DIFF_CONFIG)
        for cwd in (self.repo.path, self.repo.path / "sub"):
            with self.subTest(cwd=cwd):
                self.assertEqual(clean, patch_identity.patch_id("base", moved, cwd=cwd))
        self.assertNotEqual(clean, patch_identity.patch_id("base", reviewed, cwd=self.repo.path))

    def test_a_rebase_still_carries_over_under_every_configuration(self):
        self.configure(DIFF_CONFIG)
        reviewed = self.head("reviewed", [("sub/mod.py", "VALUE = 2\n")], gitlink="2" * 40)
        self.head("moved", [("README.md", "Readme\n\nMore.\n")])
        self.repo.git("switch", "-q", "base")
        self.repo.git("reset", "-q", "--hard", "moved")
        self.repo.git("switch", "-q", "-C", "rebased", reviewed)
        self.repo.git("rebase", "-q", "base")
        current = self.repo.git("rev-parse", "HEAD")
        self.assertNotEqual(current, reviewed)
        for cwd in (self.repo.path, self.repo.path / "sub"):
            with self.subTest(cwd=cwd):
                self.assertTrue(self.identical(reviewed, current, cwd=cwd))


if __name__ == "__main__":
    unittest.main()
