"""Tests for the policy's readers of git's pointer files (#1757): `_git_pointer` and
`_common_directory` read a worktree's `.git` file, and `_main_checkout` its `<pointer>/gitdir`
file, as git does or stricter, as integrity._named does: exactly `gitdir: ` (for `.git`), the
path verbatim, then at most one `\\n` or `\\r\\n`.

Run: python3 -m unittest discover -s .agents/policy/tests -p 'test_policy_gitdir_readers.py'
"""
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import policy  # noqa: E402

POINTER = "/repo/.git/worktrees/agent-1"

LOOSE = (
    "gitdir:" + POINTER + "\n",          # no space after the colon
    "gitdir:  " + POINTER + "\n",        # a leading space
    "gitdir: " + POINTER + " \n",        # a trailing space
    "gitdir: " + POINTER + "\t\n",       # a tab
    "gitdir: \t" + POINTER + "\n",       # a leading tab
    "gitdir: " + POINTER + "\x01\n",     # a control character
    "gitdir: " + POINTER + "\x00\n",     # a NUL byte
    "gitdir: " + POINTER + "\x7f\n",     # DEL
    "gitdir: " + POINTER + "\n\n",       # a second line ending
    "gitdir: " + POINTER + "\r\r\n",     # a carriage return before the line ending
    "gitdir: \n",                        # no path
)


class GitPointerTest(unittest.TestCase):
    def test_a_strict_pointer_names_its_path(self):
        for ending in ("", "\n", "\r\n"):
            with self.subTest(ending=ending):
                self.assertEqual(policy._git_pointer("gitdir: " + POINTER + ending), POINTER)
                self.assertEqual(policy._common_directory("gitdir: " + POINTER + ending),
                                 "/repo/.git")

    def test_a_loose_pointer_names_no_path(self):
        for text in LOOSE:
            with self.subTest(text=text):
                self.assertIsNone(policy._git_pointer(text))
                self.assertIsNone(policy._common_directory(text))

    def test_no_text_names_no_path(self):
        for text in (None, ""):
            with self.subTest(text=text):
                self.assertIsNone(policy._git_pointer(text))
                self.assertIsNone(policy._common_directory(text))


class MainCheckoutTest(unittest.TestCase):
    """`_main_checkout` reads the worktree's own path from `<pointer>/gitdir` strictly too: the
    path verbatim, then at most one `\\n` or `\\r\\n`, never the stripped path."""

    RECORDED = "/home/w/agent-1/.git"

    def main_checkout(self, recorded):
        def read_file(path):
            return recorded if path == os.path.join(POINTER, "gitdir") else None
        return policy._main_checkout(os.path.join("..", "main"), POINTER, read_file)

    def test_a_strict_gitdir_file_gives_the_worktree_path(self):
        for ending in ("", "\n", "\r\n"):
            with self.subTest(ending=ending):
                self.assertEqual(self.main_checkout(self.RECORDED + ending),
                                 "/home/w/main/.git")

    def test_a_loose_gitdir_file_gives_no_path(self):
        for text in (" " + self.RECORDED + "\n",       # a leading space
                     self.RECORDED + " \n",            # a trailing space
                     self.RECORDED + "\t\n",           # a tab
                     "\t" + self.RECORDED + "\n",      # a leading tab
                     self.RECORDED + "\x01\n",         # a control character
                     self.RECORDED + "\x00\n",         # a NUL byte
                     self.RECORDED + "\n\n",           # a second line ending
                     self.RECORDED + "\r\r\n",         # a carriage return before the ending
                     "\n"):                            # no path
            with self.subTest(text=text):
                self.assertIsNone(self.main_checkout(text))

    def test_an_absolute_workdir_needs_no_gitdir_file(self):
        self.assertEqual(policy._main_checkout("/home/w/main", POINTER, lambda path: None),
                         "/home/w/main/.git")


class OwnCheckoutTest(unittest.TestCase):
    """`git -C <dir>` counts as this repository only when both `.git` files are strict."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.root)
        (self.root / "other").mkdir()

    def own(self, here, there):
        (self.root / ".git").write_bytes(here.encode("utf-8"))
        (self.root / "other" / ".git").write_bytes(there.encode("utf-8"))

        def read_file(path):
            target = self.root / path
            return target.read_bytes().decode("utf-8") if target.is_file() else None
        return policy._own_checkout(os.path.join("other"), read_file)

    def test_two_strict_worktrees_of_one_repository_are_its_own(self):
        self.assertTrue(self.own("gitdir: /repo/.git/worktrees/a\n",
                                 "gitdir: /repo/.git/worktrees/b\r\n"))

    def test_a_loose_pointer_is_not_read_as_the_stripped_path(self):
        strict = "gitdir: /repo/.git/worktrees/b\n"
        for loose in ("gitdir: /repo/.git/worktrees/a \n", "gitdir:/repo/.git/worktrees/a\n",
                      "gitdir:  /repo/.git/worktrees/a\n"):
            with self.subTest(loose=loose):
                self.assertFalse(self.own(loose, strict))
                self.assertFalse(self.own(strict, loose))


if __name__ == "__main__":
    unittest.main()
