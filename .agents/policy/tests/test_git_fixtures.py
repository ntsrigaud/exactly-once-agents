"""Tests of git_fixtures: a repository built once per test class from a declared history, its
commits written through one `git fast-import`, and a copy of it for each test (#1615)."""
import os
import subprocess
import unittest
from unittest import mock

import git_fixtures
from git_fixtures import Commit, build_repository, repository_copy
from script_harness import QUIET_GIT

HISTORY = (
    Commit("base", "chore: base", files={"README.md": "readme\n", "old.txt": "old\n"}),
    Commit("second", "feat(core): add a thing", files={"thing.txt": "thing\n", "old.txt": None}),
    Commit("side", "fix(core): side fix", branch="side", parent="base",
           author=("Jane Doe", "jane@example.com"),
           committer=("Rick Roe", "rick@example.com")),
)


def git(path, *args):
    return subprocess.run(["git", *args], cwd=path, check=True, capture_output=True, text=True,
                          env={**os.environ, **QUIET_GIT}).stdout.strip()


class Scratch(unittest.TestCase):
    """A test class of its own for each test below, so its once-per-class fixture is fresh."""

    def runTest(self):
        pass


def scratch_test(test):
    """An instance of a new TestCase class whose test and class cleanups `test` runs."""
    cls = type("ScratchCopy", (Scratch,), {})
    instance = cls()
    test.addCleanup(cls.doClassCleanups)
    test.addCleanup(instance.doCleanups)
    return instance


class BuildRepositoryTest(unittest.TestCase):
    def setUp(self):
        self.scratch = scratch_test(self)

    def build(self, history=HISTORY, **options):
        repo, shas = repository_copy(self.scratch, history, **options)
        return repo, shas

    def test_the_declared_commits_are_on_their_branches_with_their_files(self):
        repo, shas = self.build()
        self.assertEqual(set(shas), {"base", "second", "side"})
        self.assertEqual(git(repo, "rev-parse", "main"), shas["second"])
        self.assertEqual(git(repo, "rev-parse", "side"), shas["side"])
        self.assertEqual(git(repo, "rev-parse", "main~1"), shas["base"])
        self.assertEqual(git(repo, "rev-parse", "side~1"), shas["base"])
        self.assertEqual(git(repo, "log", "-1", "--format=%B", shas["second"]),
                         "feat(core): add a thing")
        self.assertEqual(git(repo, "ls-tree", "--name-only", shas["second"]).split(),
                         ["README.md", "thing.txt"])
        self.assertEqual(git(repo, "show", f"{shas['base']}:old.txt"), "old")

    def test_a_commit_carries_its_author_and_committer(self):
        repo, shas = self.build()
        self.assertEqual(git(repo, "log", "-1", "--format=%an <%ae>|%cn <%ce>", shas["side"]),
                         "Jane Doe <jane@example.com>|Rick Roe <rick@example.com>")
        self.assertEqual(git(repo, "log", "-1", "--format=%an <%ae>|%cn <%ce>", shas["base"]),
                         "t <t@example.com>|t <t@example.com>")

    def test_the_checked_out_branch_is_clean_and_its_files_are_on_disk(self):
        repo, _ = self.build()
        self.assertEqual(git(repo, "symbolic-ref", "--short", "HEAD"), "main")
        self.assertEqual(git(repo, "status", "--porcelain"), "")
        self.assertEqual((repo / "thing.txt").read_text(), "thing\n")
        self.assertFalse((repo / "old.txt").exists())

    def test_another_branch_can_be_checked_out(self):
        repo, shas = self.build(branch="side")
        self.assertEqual(git(repo, "rev-parse", "HEAD"), shas["side"])
        self.assertEqual(git(repo, "status", "--porcelain"), "")

    def test_an_empty_commit_changes_no_file(self):
        repo, shas = self.build((Commit("base", "chore: base"), Commit("next", "feat: next")))
        self.assertEqual(git(repo, "rev-parse", "HEAD~1"), shas["base"])
        self.assertEqual(git(repo, "ls-tree", shas["next"]), "")

    def test_the_same_history_gives_the_same_shas(self):
        _, first = self.build()
        _, second = repository_copy(scratch_test(self), HISTORY)
        self.assertEqual(first, second)

    def test_all_commits_are_written_by_one_fast_import(self):
        calls = []
        real = subprocess.run

        def record(argv, *args, **kwargs):
            calls.append(list(argv))
            return real(argv, *args, **kwargs)

        with mock.patch.object(git_fixtures.subprocess, "run", side_effect=record):
            self.build()
        commands = [argv[1] for argv in calls if argv[0] == "git"]
        self.assertEqual(commands.count("fast-import"), 1, calls)
        self.assertNotIn("commit", commands)

    def test_a_malformed_history_is_refused(self):
        cases = {
            "duplicate name": (Commit("a", "x"), Commit("a", "y")),
            "unknown parent": (Commit("a", "x", parent="nowhere"),),
            "newline in a path": (Commit("a", "x", files={"a\nb": "text"}),),
        }
        for name, history in cases.items():
            with self.subTest(name), self.assertRaises(ValueError):
                git_fixtures.fast_import_stream(history)


class CopyTest(unittest.TestCase):
    def setUp(self):
        self.scratch = scratch_test(self)

    def test_the_history_is_built_once_per_class(self):
        another = type(self.scratch)()  # a second test of the same class
        self.addCleanup(another.doCleanups)
        with mock.patch.object(git_fixtures, "build_repository",
                               wraps=build_repository) as build:
            repository_copy(self.scratch, HISTORY)
            repository_copy(self.scratch, HISTORY)
            repository_copy(another, HISTORY)
        self.assertEqual(build.call_count, 1)

    def test_two_copies_are_independent(self):
        first, shas = repository_copy(self.scratch, HISTORY)
        second, same = repository_copy(self.scratch, HISTORY)
        self.assertNotEqual(first, second)
        self.assertEqual(shas, same)

        (first / "thing.txt").write_text("changed\n")
        git(first, "-c", "user.name=t", "-c", "user.email=t@example.com",
            "commit", "-q", "-am", "change the thing")
        git(first, "branch", "only-in-first")

        self.assertEqual(git(second, "rev-parse", "HEAD"), shas["second"])
        self.assertEqual((second / "thing.txt").read_text(), "thing\n")
        self.assertEqual(git(second, "branch", "--list", "only-in-first"), "")
        self.assertNotEqual(git(first, "rev-parse", "HEAD"), shas["second"])

    def test_a_copy_lies_outside_the_class_fixture(self):
        first, _ = repository_copy(self.scratch, HISTORY)
        fixture = type(self.scratch)._fixture_directory
        self.assertNotIn(fixture, first.parents)


if __name__ == "__main__":
    unittest.main()
