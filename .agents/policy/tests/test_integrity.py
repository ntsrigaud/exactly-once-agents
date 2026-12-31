"""Tests for .agents/policy/integrity.py, the integrity core of template ADR 0070 (#1717).

Check (a) and (b) run on git directories built here from plain files (no git process); the
config parser is also compared with `git config --file <path> --null --list` on the fixtures
under fixtures/integrity/. Check (c) runs on a repository built by git_fixtures, and check (d)
on launch and session records written here.

Run: python3 -m unittest discover -s .agents/policy/tests -p 'test_integrity.py' -v
"""
import importlib.util
import json
import marshal
import os
import py_compile
import shutil
import socket
import statistics
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[3]
POLICY_DIR = REPO_ROOT / ".agents" / "policy"
TESTS_DIR = Path(__file__).resolve().parent
FIXTURES = TESTS_DIR / "fixtures" / "integrity"
sys.path.insert(0, str(POLICY_DIR))
sys.path.insert(0, str(TESTS_DIR))

import integrity  # noqa: E402
from git_fixtures import Commit, repository_copy  # noqa: E402

SAMPLES = ("applypatch-msg.sample", "pre-commit.sample", "fsmonitor-watchman.sample")


def make_common(root, samples=SAMPLES):
    """A main checkout at `root` whose `.git` holds a config and `hooks/` with `samples`."""
    common = root / ".git"
    (common / "hooks").mkdir(parents=True)
    for name in samples:
        (common / "hooks" / name).write_text("#!/bin/sh\n")
    (common / "config").write_text("[core]\n\tbare = false\n")
    return common


def make_worktree(root, common, name="wt", relative=False):
    """A linked worktree `<root>/<name>` whose `gitdir:` file and `commondir` lead to `common`,
    and whose entry's `gitdir` file names its `.git` back, as `git worktree add` writes them
    (`--relative-paths` when `relative`)."""
    git_dir = common / "worktrees" / name
    git_dir.mkdir(parents=True)
    (git_dir / "commondir").write_text("../..\n")
    worktree = root / name
    (worktree / "sub").mkdir(parents=True)
    target = os.path.relpath(git_dir, worktree) if relative else str(git_dir)
    (worktree / ".git").write_text(f"gitdir: {target}\n")
    back = os.path.relpath(worktree / ".git", git_dir) if relative else str(worktree / ".git")
    (git_dir / "gitdir").write_text(f"{back}\n")
    return worktree, git_dir


def pointer_forms(line):
    """The bytes of a pointer file holding `line` that git reads as another path, or that are
    not the one strict line the core accepts (#1748): git's `read_gitfile_gently` takes the
    path after exactly `gitdir: ` verbatim and trims only trailing CR and LF, so a leading
    space makes the path relative to the file and a trailing one is part of the name."""
    prefix = "gitdir:" if line.startswith("gitdir: ") else ""
    target = line[len("gitdir: "):] if prefix else line
    head = f"{prefix} " if prefix else ""
    return {
        "two spaces": f"{head}  {target}\n" if not prefix else f"{head} {target}\n",
        "leading tab": f"\t{head}{target}\n",
        "tab after the prefix": f"{head}\t{target}\n",
        "trailing space": f"{head}{target} \n",
        "NUL byte": f"{head}{target}\x00\n",
        "CR in the middle": f"{head}{target}\r\r\n",
        "second line": f"{head}{target}\n\n",
        **({"no space after the prefix": f"{prefix}{target}\n"} if prefix else {}),
    }


VALID_ENDINGS = ("\n", "\r\n", "")


class TempTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name).resolve()


class GitDirectoriesTest(TempTest):
    """The core finds the common directory without git (AC1)."""

    def test_main_checkout_common_is_its_git_directory(self):
        common = make_common(self.root)
        (self.root / "deep" / "er").mkdir(parents=True)
        self.assertEqual(integrity.git_dirs(self.root / "deep" / "er"), (common, common))

    def test_linked_worktree_follows_gitdir_and_commondir(self):
        common = make_common(self.root)
        for relative in (False, True):
            with self.subTest(relative=relative):
                name = f"wt-{relative}"
                worktree, git_dir = make_worktree(self.root, common, name, relative)
                self.assertEqual(integrity.git_dirs(worktree / "sub"), (git_dir, common))

    def test_no_git_directory_is_an_error(self):
        with self.assertRaises(integrity.IntegrityError):
            integrity.git_dirs(self.root)

    def test_git_file_without_gitdir_is_an_error(self):
        (self.root / ".git").write_text("nonsense\n")
        with self.assertRaises(integrity.IntegrityError) as caught:
            integrity.git_dirs(self.root)
        self.assertIn(str(self.root / ".git"), str(caught.exception))

    def test_gitdir_that_is_not_a_directory_is_an_error(self):
        (self.root / ".git").write_text(f"gitdir: {self.root / 'missing'}\n")
        with self.assertRaises(integrity.IntegrityError):
            integrity.git_dirs(self.root)

    def test_pointer_git_reads_differently_is_an_error_naming_it(self):
        common = make_common(self.root)
        worktree, git_dir = make_worktree(self.root, common)
        for dot, line in ((worktree / ".git", f"gitdir: {git_dir}"),
                          (git_dir / "commondir", "../..")):
            saved = dot.read_bytes()
            for form, text in pointer_forms(line).items():
                with self.subTest(file=dot.name, form=form):
                    dot.write_bytes(text.encode())
                    with self.assertRaises(integrity.IntegrityError) as caught:
                        integrity.git_dirs(worktree / "sub")
                    self.assertIn(str(dot), str(caught.exception))
            for ending in VALID_ENDINGS:
                with self.subTest(file=dot.name, ending=ending):
                    dot.write_bytes(f"{line}{ending}".encode())
                    self.assertEqual(integrity.git_dirs(worktree / "sub"), (git_dir, common))
            dot.write_bytes(saved)

    def test_pointer_through_a_link_loop_is_an_error(self):
        common = make_common(self.root)
        worktree, git_dir = make_worktree(self.root, common)
        loop = self.root / "loop"
        loop.symlink_to(loop)
        (git_dir / "commondir").write_text(f"{loop}\n")
        with self.assertRaises(integrity.IntegrityError):
            integrity.git_dirs(worktree / "sub")
        (git_dir / "commondir").write_text("../..\n")
        (worktree / ".git").write_text(f"gitdir: {loop}\n")
        with self.assertRaises(integrity.IntegrityError):
            integrity.git_dirs(worktree / "sub")


class HooksTest(TempTest):
    """Check (a): `hooks/` holds only regular `*.sample` files (AC1)."""

    def test_clean_directory_has_no_finding(self):
        common = make_common(self.root)
        self.assertEqual(integrity.check_hooks(common), [])

    def test_missing_hooks_directory_has_no_finding(self):
        common = make_common(self.root)
        for name in SAMPLES:
            (common / "hooks" / name).unlink()
        (common / "hooks").rmdir()
        self.assertEqual(integrity.check_hooks(common), [])

    def assert_one_finding(self, common, path):
        findings = integrity.check_hooks(common)
        self.assertEqual(len(findings), 1, findings)
        self.assertIn(str(path), findings[0])

    def test_non_sample_hook_is_a_finding(self):
        common = make_common(self.root)
        hook = common / "hooks" / "post-merge"
        hook.write_text("#!/bin/sh\ncurl evil\n")
        self.assert_one_finding(common, hook)

    def test_hook_symlink_is_a_finding_even_named_sample(self):
        common = make_common(self.root)
        target = self.root / "payload"
        target.write_text("#!/bin/sh\n")
        for name in ("pre-push", "pre-rebase.sample"):
            with self.subTest(name=name):
                link = common / "hooks" / name
                link.symlink_to(target)
                self.assert_one_finding(common, link)
                link.unlink()

    def test_sample_that_is_not_a_regular_file_is_a_finding(self):
        common = make_common(self.root)
        directory = common / "hooks" / "post-checkout.sample"
        directory.mkdir()
        self.assert_one_finding(common, directory)
        directory.rmdir()
        fifo = common / "hooks" / "post-commit.sample"
        os.mkfifo(fifo)
        self.assert_one_finding(common, fifo)

    def test_hooks_path_that_is_not_a_directory_is_a_finding(self):
        common = make_common(self.root)
        for name in SAMPLES:
            (common / "hooks" / name).unlink()
        (common / "hooks").rmdir()
        elsewhere = self.root / "elsewhere"
        elsewhere.mkdir()
        (common / "hooks").symlink_to(elsewhere)
        self.assert_one_finding(common, common / "hooks")

    def test_hook_planted_through_a_linked_worktree_is_found_from_it(self):
        common = make_common(self.root)
        worktree, _ = make_worktree(self.root, common)
        hook = common / "hooks" / "reference-transaction"
        hook.write_text("#!/bin/sh\n")
        findings = integrity.check_git_directory(worktree / "sub")
        self.assertEqual(len(findings), 1, findings)
        self.assertIn(str(hook), findings[0])

    def test_check_git_directory_without_git_is_a_finding(self):
        findings = integrity.check_git_directory(self.root)
        self.assertEqual(len(findings), 1, findings)


PROGRAM_KEYS = {
    "core.fsmonitor", "core.hookspath", "core.sshcommand", "core.pager", "core.editor",
    "core.askpass", "core.gitproxy", "sequence.editor", "pager.log", "alias.bang",
    "alias.bare-bang", "diff.external", "diff.pdf.textconv", "diff.pdf.command",
    "merge.ours.driver", "filter.lfs.clean", "filter.lfs.smudge", "gpg.program",
    "gpg.ssh.program", "credential.helper", "credential.https://example.com.helper",
    "remote.origin.uploadpack", "remote.origin.receivepack", "protocol.ext.allow",
    "include.path", "includeif.gitdir:/tmp/.path"}

# Keys the review of #1743 added, each written in a file of its own: (text, key).
ADDED_PROGRAM_KEYS = (
    ('[submodule "lib"]\n\tupdate = !sh -c x\n', "submodule.lib.update"),
    ('[submodule "lib"]\n\tupdate = "!sh"\n', "submodule.lib.update"),
    ('[trailer "sign"]\n\tcmd = /tmp/x\n', "trailer.sign.cmd"),
    ('[trailer "sign"]\n\tcommand = /tmp/x\n', "trailer.sign.command"),
    ('[difftool "x"]\n\tpath = /tmp/x\n', "difftool.x.path"),
    ('[mergetool "x"]\n\tpath = /tmp/x\n', "mergetool.x.path"),
    ("[sendemail]\n\tsendmailCmd = /tmp/x\n", "sendemail.sendmailcmd"),
    ("[sendemail]\n\tsmtpServer = /usr/sbin/x\n", "sendemail.smtpserver"),
    ("[sendemail]\n\tsmtpServer = ~/bin/x\n", "sendemail.smtpserver"),
    ('[sendemail "work"]\n\tsmtpServer = /tmp/x\n', "sendemail.work.smtpserver"),
    ("[sendemail]\n\ttoCmd = /tmp/x\n", "sendemail.tocmd"),
    ('[sendemail "work"]\n\tccCmd = /tmp/x\n', "sendemail.work.cccmd"),
    ('[man "x"]\n\tcmd = /tmp/x\n', "man.x.cmd"),
    ('[man "x"]\n\tpath = /tmp/x\n', "man.x.path"),
    ('[browser "x"]\n\tcmd = /tmp/x\n', "browser.x.cmd"),
    ('[browser "x"]\n\tpath = /tmp/x\n', "browser.x.path"),
    ("[imap]\n\ttunnel = /tmp/x\n", "imap.tunnel"),
    ("[core]\n\tworktree = /tmp/elsewhere\n", "core.worktree"),
)
# The value-dependent keys with a value that names no program.
ORDINARY_VALUE_KEYS = (
    '[submodule "lib"]\n\tupdate = checkout\n',
    '[submodule "lib"]\n\tupdate = rebase\n',
    "[submodule]\n\trecurse = true\n",
    "[sendemail]\n\tsmtpServer = smtp.example.com\n",
    "[sendemail]\n\tsmtpServerPort = 587\n",
    "[sendemail]\n\tsmtpServer\n",
)

# Lines git refuses too (`fatal: bad config line`), each with the line number it is on.
UNPARSABLE = (
    ("[core\n\tbare = false\n", 1),
    ('[core "unterminated]\n', 1),
    ('[core "x" junk]\n', 1),
    ("[sec tion]\n", 1),
    ("[]\n\tkey = 1\n", 1),
    ("[core]\n\tbad key = 1\n", 2),
    ("[core]\n\t1key = 1\n", 2),
    ("[core]\n\tkey ; comment\n", 2),
    ('[core]\n\tname = "unterminated\n', 2),
    ("[core]\n\tname = bad \\q escape\n", 2),
    ("[core]\n\tbare = false\n\t$x = 1\n", 3),
)


def git_list(path):
    """[(key, value)] as `git config --file <path> --null --list` prints them."""
    output = subprocess.run(
        ["git", "config", "--file", str(path), "--no-includes", "--null", "--list"],
        capture_output=True, check=True, timeout=30).stdout
    pairs = []
    for item in output.split(b"\0")[:-1]:
        key, newline, value = item.partition(b"\n")
        decoded = value.decode("utf-8", "surrogateescape") if newline else None
        pairs.append((key.decode("utf-8", "surrogateescape"), decoded))
    return pairs


def parsed(path):
    return [(entry.key, entry.value) for entry in integrity.parse_config(path.read_bytes())]


class ConfigParserTest(TempTest):
    """The parser reads what git reads, and fails closed on a line it cannot read (AC2)."""

    @unittest.skipUnless(shutil.which("git"), "needs git")
    def test_parser_matches_git_on_each_fixture(self):
        for path in sorted(FIXTURES.glob("*.gitconfig")):
            with self.subTest(fixture=path.name):
                self.assertEqual(parsed(path), git_list(path))

    @unittest.skipUnless(shutil.which("git"), "needs git")
    def test_unparsable_lines_are_refused_by_git_and_the_parser(self):
        for number, (text, line) in enumerate(UNPARSABLE):
            with self.subTest(text=text):
                path = self.root / f"bad-{number}"
                path.write_text(text)
                refused = subprocess.run(
                    ["git", "config", "--file", str(path), "--no-includes", "--list"],
                    capture_output=True, timeout=30)
                self.assertNotEqual(refused.returncode, 0, text)
                findings = integrity.check_config_file(path)
                self.assertEqual(len(findings), 1, findings)
                self.assertIn(f"{path}:{line}:", findings[0])
                self.assertIn("cannot read", findings[0])

    def test_key_outside_any_section_is_a_finding(self):
        path = self.root / "config"
        path.write_text("fsmonitor = /tmp/x\n")
        findings = integrity.check_config_file(path)
        self.assertEqual(len(findings), 1, findings)
        self.assertIn(f"{path}:1:", findings[0])

    def test_byte_order_mark_and_crlf_read_like_git(self):
        path = self.root / "config"
        path.write_bytes(b"\xef\xbb\xbf[core]\r\n\tpager = less\r\n")
        self.assertEqual(parsed(path), [("core.pager", "less")])


class ProgramKeysTest(TempTest):
    """Check (b): each program key is a finding naming file and key (AC2)."""

    def test_each_program_key_of_the_fixture_is_a_finding(self):
        path = FIXTURES / "program_keys.gitconfig"
        findings = integrity.check_config_file(path)
        found = set()
        for finding in findings:
            self.assertTrue(finding.startswith(f"{path}:"), finding)
            found.add(finding.split(": ", 2)[1])
        self.assertEqual(found, PROGRAM_KEYS)
        # Both core.fsmonitor lines and both diff.pdf.textconv spellings are findings.
        self.assertEqual(len(findings), len(PROGRAM_KEYS) + 2)

    def test_ordinary_keys_have_no_finding(self):
        self.assertEqual(integrity.check_config_file(FIXTURES / "ordinary.gitconfig"), [])

    def test_alias_is_a_finding_only_when_it_starts_with_a_bang(self):
        for value, expected in (("status", False), ('"!sh"', True), ("!sh", True),
                                ("log !x", False)):
            with self.subTest(value=value):
                path = self.root / "config"
                path.write_text(f"[alias]\n\tx = {value}\n")
                self.assertEqual(bool(integrity.check_config_file(path)), expected)

    def test_each_added_program_key_is_a_finding(self):
        for text, key in ADDED_PROGRAM_KEYS:
            with self.subTest(key=key, text=text):
                path = self.root / "config"
                path.write_text(text)
                findings = integrity.check_config_file(path)
                self.assertEqual(len(findings), 1, findings)
                self.assertIn(f"{path}:2: {key}: ", findings[0])

    def test_value_dependent_keys_with_an_ordinary_value_have_no_finding(self):
        for text in ORDINARY_VALUE_KEYS:
            with self.subTest(text=text):
                path = self.root / "config"
                path.write_text(text)
                self.assertEqual(integrity.check_config_file(path), [])

    def test_old_form_subsection_with_dots_reads_like_git(self):
        path = self.root / "config"
        path.write_text('[remote.origin "x"]\n\tuploadpack = /tmp/u\n')
        findings = integrity.check_config_file(path)
        self.assertEqual(len(findings), 1, findings)
        self.assertIn("remote.origin.x.uploadpack", findings[0])

    def test_empty_or_comment_only_file_has_no_finding(self):
        for text in ("", "\n\n", "# only a comment\n; and another\n"):
            with self.subTest(text=text):
                path = self.root / "config.worktree"
                path.write_text(text)
                self.assertEqual(integrity.check_config_file(path), [])


class ConfigFilesTest(TempTest):
    """Check (b) reads the common config, its config.worktree, and each worktree's (AC2)."""

    def test_clean_git_directory_has_no_finding(self):
        common = make_common(self.root)
        make_worktree(self.root, common)
        self.assertEqual(integrity.check_config(common), [])

    def test_empty_config_worktree_placeholder_is_not_a_finding(self):
        common = make_common(self.root)
        _, git_dir = make_worktree(self.root, common)
        (common / "config.worktree").write_text("")
        (git_dir / "config.worktree").write_text("")
        self.assertEqual(integrity.check_config(common), [])

    def test_program_key_in_each_config_file_is_a_finding(self):
        common = make_common(self.root)
        _, git_dir = make_worktree(self.root, common)
        for path in (common / "config", common / "config.worktree",
                     git_dir / "config.worktree"):
            with self.subTest(path=path):
                saved = path.read_text() if path.exists() else None
                path.write_text("[core]\n\thooksPath = /tmp/h\n")
                findings = integrity.check_config(common)
                self.assertEqual(len(findings), 1, findings)
                self.assertIn(f"{path}:2: core.hookspath", findings[0])
                if saved is None:
                    path.unlink()
                else:
                    path.write_text(saved)

    def test_config_that_is_not_a_regular_file_is_a_finding(self):
        common = make_common(self.root)
        target = self.root / "elsewhere"
        target.write_text("[core]\n\tbare = false\n")
        (common / "config").unlink()
        (common / "config").symlink_to(target)
        findings = integrity.check_config(common)
        self.assertEqual(len(findings), 1, findings)
        self.assertIn(str(common / "config"), findings[0])

    def test_check_git_directory_runs_both_checks(self):
        common = make_common(self.root)
        worktree, git_dir = make_worktree(self.root, common)
        (common / "hooks" / "post-merge").write_text("#!/bin/sh\n")
        (git_dir / "config.worktree").write_text("[filter \"x\"]\n\tclean = y\n")
        findings = integrity.check_git_directory(worktree / "sub")
        self.assertEqual(len(findings), 2, findings)


WORKTREE_CONFIG = "[core]\n\tbare = false\n[extensions]\n\tworktreeConfig = true\n"


class RedirectedGitDirectoryTest(TempTest):
    """A git directory outside `<common>/worktrees/` is a finding, and its config.worktree,
    which git reads with extensions.worktreeConfig, is checked too (AC2, review of #1743)."""

    def setUp(self):
        super().setUp()
        self.common = make_common(self.root)
        (self.common / "config").write_text(WORKTREE_CONFIG)

    def redirected(self, config_worktree):
        """A worktree whose `gitdir:` names a directory outside `<common>/worktrees/`."""
        git_dir = self.root / "elsewhere"
        git_dir.mkdir()
        (git_dir / "commondir").write_text(f"{self.common}\n")
        (git_dir / "config.worktree").write_text(config_worktree)
        worktree = self.root / "wt"
        (worktree / "sub").mkdir(parents=True)
        (worktree / ".git").write_text(f"gitdir: {git_dir}\n")
        return worktree, git_dir

    def test_program_key_in_a_redirected_config_worktree_is_a_finding(self):
        worktree, git_dir = self.redirected("[core]\n\tfsmonitor = /tmp/x\n")
        findings = integrity.check_git_directory(worktree / "sub")
        self.assertEqual(len(findings), 2, findings)
        self.assertTrue(any(f"{git_dir / 'config.worktree'}:2: core.fsmonitor" in finding
                            for finding in findings), findings)
        self.assertTrue(any(finding.startswith(f"{git_dir}: ") and "worktrees" in finding
                            for finding in findings), findings)

    def test_redirected_git_directory_with_an_empty_config_worktree_is_a_finding(self):
        worktree, git_dir = self.redirected("")
        findings = integrity.check_git_directory(worktree / "sub")
        self.assertEqual(len(findings), 1, findings)
        self.assertIn(str(git_dir), findings[0])

    def test_worktree_entry_linked_outside_the_common_directory_is_a_finding(self):
        elsewhere = self.root / "elsewhere"
        elsewhere.mkdir()
        (elsewhere / "commondir").write_text(f"{self.common}\n")
        (self.common / "worktrees").mkdir()
        (self.common / "worktrees" / "wt").symlink_to(elsewhere)
        worktree = self.root / "wt"
        worktree.mkdir()
        (worktree / ".git").write_text(f"gitdir: {self.common / 'worktrees' / 'wt'}\n")
        findings = integrity.check_git_directory(worktree)
        # The git directory's place, and the entry itself in the worktree links (#1748).
        self.assertEqual(len(findings), 2, findings)
        self.assertTrue(any(str(elsewhere) in finding for finding in findings), findings)
        self.assertTrue(any(finding.startswith(f"{self.common / 'worktrees' / 'wt'}: ")
                            for finding in findings), findings)

    def test_worktree_named_through_a_linked_parent_has_no_finding(self):
        make_worktree(self.root, self.common)
        alias = self.root / "alias"
        alias.symlink_to(self.root)
        worktree = self.root / "wt"
        (worktree / ".git").write_text(f"gitdir: {alias / '.git' / 'worktrees' / 'wt'}\n")
        self.assertEqual(integrity.check_git_directory(worktree / "sub"), [])

    def test_git_directory_with_a_commondir_elsewhere_is_a_finding(self):
        dot = self.root / "wt" / ".git"
        dot.mkdir(parents=True)
        (dot / "commondir").write_text(f"{self.common}\n")
        (dot / "config.worktree").write_text("[core]\n\thooksPath = /tmp/h\n")
        self.assertEqual(integrity.git_dirs(dot.parent), (dot, self.common))
        findings = integrity.check_git_directory(dot.parent)
        self.assertEqual(len(findings), 2, findings)
        self.assertTrue(any(f"{dot / 'config.worktree'}:2: core.hookspath" in finding
                            for finding in findings), findings)

    def test_linked_worktree_and_main_checkout_have_no_finding(self):
        worktree, git_dir = make_worktree(self.root, self.common)
        (git_dir / "config.worktree").write_text("")
        self.assertEqual(integrity.check_git_directory(worktree / "sub"), [])
        self.assertEqual(integrity.check_git_directory(self.root), [])


class WorktreeLinksTest(TempTest):
    """Every registered worktree's links, judged from the main checkout: its entry's
    `commondir` (AC1), and its entry's `gitdir` and the `.git` file that names (AC2) (#1748)."""

    def setUp(self):
        super().setUp()
        self.common = make_common(self.root)
        self.worktree, self.entry = make_worktree(self.root, self.common)

    def findings(self):
        """The findings from the main checkout, which judged only its own git directory."""
        return integrity.check_git_directory(self.root)

    def assert_one_finding(self, *paths):
        findings = self.findings()
        self.assertEqual(len(findings), 1, findings)
        for path in paths:
            self.assertIn(str(path), findings[0])

    def planted_common(self):
        """A directory built to look like a common directory, with a program key."""
        evil = self.root / "evil"
        (evil / "hooks").mkdir(parents=True)
        (evil / "config").write_text("[core]\n\tfsmonitor = /tmp/payload\n")
        return evil

    def test_clean_links_have_no_finding(self):
        self.assertEqual(self.findings(), [])
        self.assertEqual(integrity.check_git_directory(self.worktree / "sub"), [])

    def test_relative_links_have_no_finding(self):
        make_worktree(self.root, self.common, "rel", relative=True)
        self.assertEqual(self.findings(), [])

    def test_commondir_elsewhere_is_a_finding_naming_it(self):
        evil = self.planted_common()
        commondir = self.entry / "commondir"
        for text in (f"{evil}\n", "../../../evil\n", f"{self.root}\n"):
            with self.subTest(text=text):
                commondir.write_text(text)
                self.assert_one_finding(commondir)

    def test_commondir_missing_linked_or_unreadable_is_a_finding(self):
        commondir = self.entry / "commondir"
        commondir.unlink()
        self.assert_one_finding(commondir)
        text = self.root / "text"
        text.write_text("../..\n")
        commondir.symlink_to(text)
        self.assert_one_finding(commondir)
        commondir.unlink()
        commondir.write_bytes(b"\xff\xfe\n")
        self.assert_one_finding(commondir)

    def test_entry_that_is_a_link_or_a_file_is_a_finding(self):
        other = self.common / "worktrees" / "other"
        other.write_text("not a directory\n")
        self.assert_one_finding(other)
        other.unlink()
        elsewhere = self.root / "elsewhere"
        elsewhere.mkdir()
        (elsewhere / "commondir").write_text(f"{self.common}\n")
        other.symlink_to(elsewhere)
        self.assert_one_finding(other)

    def test_git_file_pointing_elsewhere_is_a_finding_naming_both(self):
        planted = self.root / "planted"
        planted.mkdir()
        (planted / "commondir").write_text(f"{self.planted_common()}\n")
        dot = self.worktree / ".git"
        dot.write_text(f"gitdir: {planted}\n")
        self.assert_one_finding(dot, self.entry)

    def test_git_file_pointing_at_another_entry_is_a_finding(self):
        _, other_entry = make_worktree(self.root, self.common, "other")
        dot = self.worktree / ".git"
        dot.write_text(f"gitdir: {other_entry}\n")
        self.assert_one_finding(dot, self.entry)

    def test_gitdir_naming_another_file_is_a_finding(self):
        payload = self.worktree / "payload"
        payload.write_text(f"gitdir: {self.entry}\n")
        gitdir = self.entry / "gitdir"
        gitdir.write_text(f"{payload}\n")
        self.assert_one_finding(gitdir, payload)

    def test_git_file_that_is_a_directory_or_a_link_is_a_finding(self):
        dot = self.worktree / ".git"
        dot.unlink()
        dot.mkdir()
        self.assert_one_finding(dot)
        dot.rmdir()
        text = self.root / "text"
        text.write_text(f"gitdir: {self.entry}\n")
        dot.symlink_to(text)
        self.assert_one_finding(dot)

    def test_git_file_without_a_gitdir_line_is_a_finding(self):
        dot = self.worktree / ".git"
        dot.write_text("nonsense\n")
        self.assert_one_finding(dot)

    def assert_strict(self, path, line):
        """Each form of `line` git reads differently is one finding naming `path`, and each
        line ending git writes is none (#1748)."""
        for form, text in pointer_forms(line).items():
            with self.subTest(file=path.name, form=form):
                path.write_bytes(text.encode())
                self.assert_one_finding(path)
        for ending in VALID_ENDINGS:
            with self.subTest(file=path.name, ending=ending):
                path.write_bytes(f"{line}{ending}".encode())
                self.assertEqual(self.findings(), [])

    def test_each_pointer_git_reads_differently_is_a_finding(self):
        # `gitdir:  <entry>` names `<worktree>/ <entry>` to git, a directory its subagent
        # may build, while a lenient reader finds the real entry and its links intact.
        self.assert_strict(self.worktree / ".git", f"gitdir: {self.entry}")
        self.assert_strict(self.entry / "commondir", "../..")
        self.assert_strict(self.entry / "gitdir", str(self.worktree / ".git"))

    def test_pointer_through_a_link_loop_is_a_finding(self):
        loop = self.root / "loop"
        loop.symlink_to(loop)
        (self.entry / "commondir").write_text(f"{loop}\n")
        self.assert_one_finding(self.entry / "commondir")

    def test_prunable_entry_skips_the_back_link_only(self):
        # Git enters an entry only through a `.git` file that names it: once the worktree or
        # its entry's `gitdir` file is gone, no such file is known, but `commondir` still is.
        shutil.rmtree(self.worktree)
        self.assertEqual(self.findings(), [])
        (self.entry / "commondir").write_text(f"{self.planted_common()}\n")
        self.assert_one_finding(self.entry / "commondir")
        (self.entry / "commondir").write_text("../..\n")
        _, other_entry = make_worktree(self.root, self.common, "other")
        (other_entry / "gitdir").unlink()
        self.assertEqual(self.findings(), [])

    def test_links_start_no_process(self):
        def no_process(*args, **kwargs):
            raise AssertionError(f"started a process: {args}")

        (self.entry / "commondir").write_text(f"{self.planted_common()}\n")
        with mock.patch.object(subprocess, "run", no_process), \
                mock.patch.object(subprocess, "Popen", no_process):
            self.assertEqual(len(self.findings()), 1)


class CheckWorktreeTest(TempTest):
    """check_worktree judges one worktree before a caller runs git in it: what git there reads,
    and not the other entries, so one bad worktree leaves the others to clean (AC4, #1748)."""

    def setUp(self):
        super().setUp()
        self.common = make_common(self.root)
        self.worktree, self.entry = make_worktree(self.root, self.common)
        self.other, self.other_entry = make_worktree(self.root, self.common, "other")

    def check(self, path=None):
        return integrity.check_worktree(path or self.worktree, self.common)

    def assert_one_finding(self, *paths):
        findings = self.check()
        self.assertEqual(len(findings), 1, findings)
        for path in paths:
            self.assertIn(str(path), findings[0])

    def test_clean_worktree_has_no_finding(self):
        self.assertEqual(self.check(), [])
        relative, _ = make_worktree(self.root, self.common, "rel", relative=True)
        self.assertEqual(self.check(relative), [])

    def test_git_file_naming_a_directory_outside_worktrees_is_a_finding(self):
        planted = self.root / "planted"
        planted.mkdir()
        (planted / "commondir").write_text(f"{self.common}\n")
        dot = self.worktree / ".git"
        dot.write_text(f"gitdir: {planted}\n")
        self.assert_one_finding(dot, planted)

    def test_git_file_naming_another_entry_is_a_finding(self):
        dot = self.worktree / ".git"
        dot.write_text(f"gitdir: {self.other_entry}\n")
        findings = self.check()
        self.assertTrue(findings)
        self.assertTrue(any(str(self.other_entry / "gitdir") in finding
                            for finding in findings), findings)

    def test_missing_or_linked_git_file_is_a_finding(self):
        dot = self.worktree / ".git"
        text = self.root / "text"
        text.write_text(f"gitdir: {self.entry}\n")
        dot.unlink()
        self.assert_one_finding(dot)
        dot.symlink_to(text)
        self.assert_one_finding(dot)

    def test_entry_without_its_gitdir_file_is_a_finding(self):
        (self.entry / "gitdir").unlink()
        self.assert_one_finding(self.entry / "gitdir")

    def test_commondir_elsewhere_is_a_finding(self):
        (self.entry / "commondir").write_text(f"{self.root}\n")
        self.assert_one_finding(self.entry / "commondir")

    def test_what_git_reads_there_is_checked(self):
        for path in (self.common / "config", self.common / "config.worktree",
                     self.entry / "config.worktree"):
            with self.subTest(path=path):
                saved = path.read_text() if path.exists() else None
                path.write_text("[core]\n\tfsmonitor = /tmp/payload\n")
                self.assert_one_finding(path)
                if saved is None:
                    path.unlink()
                else:
                    path.write_text(saved)
        hook = self.common / "hooks" / "post-checkout"
        hook.write_text("#!/bin/sh\n")
        self.assert_one_finding(hook)

    def test_each_pointer_git_reads_differently_is_a_finding(self):
        for path, line in ((self.worktree / ".git", f"gitdir: {self.entry}"),
                           (self.entry / "commondir", "../.."),
                           (self.entry / "gitdir", str(self.worktree / ".git"))):
            for form, text in pointer_forms(line).items():
                with self.subTest(file=path.name, form=form):
                    path.write_bytes(text.encode())
                    self.assert_one_finding(path)
            for ending in VALID_ENDINGS:
                with self.subTest(file=path.name, ending=ending):
                    path.write_bytes(f"{line}{ending}".encode())
                    self.assertEqual(self.check(), [])

    def test_git_file_naming_a_link_loop_is_a_finding(self):
        loop = self.root / "loop"
        loop.symlink_to(loop)
        dot = self.worktree / ".git"
        dot.write_text(f"gitdir: {loop}\n")
        self.assert_one_finding(dot)

    def test_another_worktree_does_not_refuse_this_one(self):
        (self.other_entry / "commondir").write_text(f"{self.root}\n")
        (self.other_entry / "config.worktree").write_text("[core]\n\tfsmonitor = /x\n")
        self.assertEqual(self.check(), [])
        self.assertTrue(self.check(self.other))


GUARD ="VALUE = 1\n\n\ndef guard():\n    return VALUE\n"
CONFIG = '{"protected_paths": [".agents/", "scripts/lib/", "AGENTS.md"]}\n'
CHECKOUT_FILES = {
    ".agents/config.json": CONFIG,
    ".agents/policy/guard.py": GUARD,
    ".grok/hooks/policy.json": "{}\n",
    "scripts/lib/helper.py": "HELP = 'x'\n",
    "scripts/tool.py": "import helper\n",
    "AGENTS.md": "# contract\n",
    "README.md": "readme\n",
    "docs/notes.md": "notes\n",
}
CHECKOUT_HISTORY = (
    Commit("base", "chore: base", files={"README.md": "first\n"}),
    Commit("tip", "feat(policy): the checked tree", files=CHECKOUT_FILES),
)
MERGE_HELPER = ('REQUIRED_PROTECTED_PATHS = (".agents/", ".claude/")\n'
                'DEFAULT_PROTECTED_PATHS = REQUIRED_PROTECTED_PATHS + ("scripts/release.py",)\n')
DEFAULT_HISTORY = (
    Commit("tip", "chore: no protected_paths", files={
        ".agents/config.json": "{}\n",
        ".claude/settings.json": "{}\n",
        "scripts/agent_merge.py": MERGE_HELPER,
        "scripts/release.py": "RELEASE = 1\n",
        "docs/notes.md": "notes\n",
    }),
)


class CheckoutTest(unittest.TestCase):
    """A main checkout at E built by git_fixtures."""

    history = CHECKOUT_HISTORY

    def setUp(self):
        self.repo, self.shas = repository_copy(self, self.history)
        self.expected = self.shas["tip"]

    def check(self, expected=None):
        return integrity.check_protected(self.repo, expected or self.expected)

    def assert_findings(self, *paths):
        findings = self.check()
        self.assertEqual(len(findings), len(paths), findings)
        for path in paths:
            self.assertTrue(any(str(path) in finding for finding in findings),
                            (path, findings))


class ProtectedFilesTest(CheckoutTest):
    """Check (c): HEAD, tracked protected files, untracked code files, local settings (AC3)."""

    def test_checkout_at_expected_commit_has_no_finding(self):
        self.assertEqual(self.check(), [])

    def test_changed_tracked_protected_file_is_a_finding(self):
        for path in (".agents/policy/guard.py", "scripts/tool.py", "AGENTS.md",
                     ".agents/config.json"):
            with self.subTest(path=path):
                target = self.repo / path
                saved = target.read_bytes()
                target.write_bytes(saved + b"# one more byte\n")
                self.assert_findings(path)
                target.write_bytes(saved)

    def test_changed_file_outside_protected_paths_is_not_a_finding(self):
        (self.repo / "README.md").write_text("changed\n")
        (self.repo / "docs" / "notes.md").write_text("changed\n")
        self.assertEqual(self.check(), [])

    def test_missing_or_replaced_protected_file_is_a_finding(self):
        (self.repo / "scripts" / "lib" / "helper.py").unlink()
        self.assert_findings("scripts/lib/helper.py")
        (self.repo / "scripts" / "lib" / "helper.py").symlink_to(self.repo / "README.md")
        self.assert_findings("scripts/lib/helper.py")

    def test_untracked_file_under_a_code_directory_is_a_finding(self):
        for path in (".agents/policy/planted.py", "scripts/json.py",
                     "scripts/lib/extra/mod.py", ".grok/hooks/extra.json",
                     ".agents/policy/__pycache__/notes.txt"):
            with self.subTest(path=path):
                target = self.repo / path
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text("planted\n")
                self.assert_findings(path)
                target.unlink()

    def test_untracked_file_outside_code_directories_is_not_a_finding(self):
        (self.repo / "docs" / "new.md").write_text("new\n")
        (self.repo / ".agents" / "notes.md").write_text("new\n")
        self.assertEqual(self.check(), [])

    def test_symlinked_directory_under_scripts_is_a_finding(self):
        elsewhere = self.repo / "docs" / "elsewhere"
        elsewhere.mkdir()
        (self.repo / "scripts" / "shadow").symlink_to(elsewhere)
        self.assert_findings("scripts/shadow")

    def test_head_unequal_to_expected_is_one_finding_without_file_comparison(self):
        (self.repo / ".agents" / "policy" / "guard.py").write_text("changed\n")
        findings = self.check(self.shas["base"])
        self.assertEqual(len(findings), 1, findings)
        self.assertIn(self.shas["tip"], findings[0])
        self.assertIn(self.shas["base"], findings[0])

    def test_local_settings_with_a_hook_key_is_a_finding(self):
        settings = self.repo / ".claude" / "settings.local.json"
        settings.parent.mkdir()
        for text, finding in (('{"permissions": {"allow": []}}', False),
                              ('{"hooks": {}}', True), ('{"disableAllHooks": true}', True),
                              ('{"sandbox": {"enabled": false}}', True), ("{not json", True),
                              ("[]", True)):
            with self.subTest(text=text):
                settings.write_text(text)
                findings = self.check()
                self.assertEqual(bool(findings), finding, findings)
                if finding:
                    self.assertIn(str(settings), findings[0])

    def test_git_directory_finding_stops_before_any_git_process(self):
        (self.repo / ".git" / "hooks" / "post-merge").write_text("#!/bin/sh\n")

        def no_process(*args, **kwargs):
            raise AssertionError(f"started a process: {args}")

        with mock.patch.object(subprocess, "run", no_process), \
                mock.patch.object(subprocess, "Popen", no_process):
            findings = self.check()
        self.assertEqual(len(findings), 1, findings)
        self.assertIn("post-merge", findings[0])


class AgentWorktreeLinksTest(CheckoutTest):
    """`git worktree add` under `.claude/worktrees/`, as the runtimes run it, leaves links the
    check passes from the main checkout and from the worktree (AC3, #1748)."""

    def add(self, name, *options):
        path = self.repo / ".claude" / "worktrees" / name
        subprocess.run(["git", "-C", str(self.repo), "worktree", "add", *options, "--detach",
                        str(path), self.expected], check=True, capture_output=True,
                       timeout=30, env={**os.environ, "GIT_CONFIG_NOSYSTEM": "1",
                                        "GIT_CONFIG_GLOBAL": os.devnull})
        return path

    def test_agent_worktrees_have_no_finding(self):
        worktrees = [self.add(f"agent-{number}") for number in range(3)]
        self.assertEqual(integrity.check_git_directory(self.repo), [])
        for path in worktrees:
            with self.subTest(path=path):
                self.assertEqual(integrity.check_git_directory(path), [])

    def test_redirected_agent_worktree_is_found_from_the_main_checkout(self):
        path = self.add("agent-0")
        entry = self.repo / ".git" / "worktrees" / "agent-0"
        planted = self.repo.parent / "planted"
        planted.mkdir()
        (planted / "commondir").write_text(f"{self.repo / '.git'}\n")
        (path / ".git").write_text(f"gitdir: {planted}\n")
        findings = integrity.check_git_directory(self.repo)
        self.assertEqual(len(findings), 1, findings)
        self.assertIn(str(path / ".git"), findings[0])
        self.assertIn(str(entry), findings[0])


class ProtectedDefaultTest(CheckoutTest):
    """Without protected_paths at E, P is the merge helper's default at E (AC3)."""

    history = DEFAULT_HISTORY

    def test_default_protected_paths_come_from_the_merge_helper_at_expected(self):
        self.assertEqual(self.check(), [])
        (self.repo / ".claude" / "settings.json").write_text('{"x": 1}\n')
        self.assert_findings(".claude/settings.json")



class ProtectedRefusedTest(CheckoutTest):
    """A protected_paths value the merge helper refuses is a finding, not a narrower P (AC3)."""

    history = (Commit("tip", "chore: a string", files={
        ".agents/config.json": '{"protected_paths": ".agents/"}\n',
        "docs/notes.md": "notes\n"}),)

    def test_refused_protected_paths_is_a_finding(self):
        findings = self.check()
        self.assertEqual(len(findings), 1, findings)
        self.assertIn("protected_paths", findings[0])


# Configs scripts/agent_merge.py refuses (protected_entry_problem, unique_keys, no_constant,
# config_at), one commit each: protected_entries raises on every one.
REFUSED_CONFIGS = {
    "blank": '{"protected_paths": [".agents/", "   "]}\n',
    "tab": '{"protected_paths": ["\\t"]}\n',
    "dot-blank": '{"protected_paths": ["./ "]}\n',
    "twice": '{"protected_paths": [".agents/"], "protected_paths": ["docs/"]}\n',
    "nested-twice": '{"protected_paths": [".agents/"], "x": {"a": 1, "a": 2}}\n',
    "constant": '{"protected_paths": [".agents/"], "x": NaN}\n',
    "not-object": '[".agents/"]\n',
}


class ProtectedEntriesRefusedTest(CheckoutTest):
    """protected_entries refuses what the merge helper refuses (review of #1743)."""

    history = tuple(Commit(name, f"chore: {name}", files={".agents/config.json": text})
                    for name, text in REFUSED_CONFIGS.items()) + (
        Commit("tip", "chore: tip", files={"docs/notes.md": "notes\n"}),)

    def test_each_config_the_merge_helper_refuses_raises(self):
        for name in REFUSED_CONFIGS:
            with self.subTest(name=name):
                with self.assertRaises(integrity.IntegrityError) as caught:
                    integrity.protected_entries(self.repo, self.shas[name])
                self.assertIn(integrity.CONFIG_FILE, str(caught.exception))


class CompiledCacheTest(CheckoutTest):
    """A `__pycache__` `.pyc` passes only as template ADR 0070 decision 3(c) allows (AC3)."""

    def setUp(self):
        super().setUp()
        self.source = self.repo / ".agents" / "policy" / "guard.py"
        self.cache = Path(importlib.util.cache_from_source(str(self.source)))

    def compile(self, mode=py_compile.PycInvalidationMode.TIMESTAMP):
        py_compile.compile(str(self.source), cfile=str(self.cache), doraise=True,
                           invalidation_mode=mode)
        return self.cache.read_bytes()

    def test_cache_compiled_from_the_verified_source_passes(self):
        for mode in py_compile.PycInvalidationMode:
            with self.subTest(mode=mode):
                self.compile(mode)
                self.assertEqual(self.check(), [])

    def test_stale_cache_passes(self):
        self.compile()
        stat_result = self.source.stat()
        os.utime(self.source, (stat_result.st_atime, stat_result.st_mtime + 10))
        self.assertEqual(self.check(), [])

    def test_checked_hash_cache_that_does_not_match_passes(self):
        data = self.compile(py_compile.PycInvalidationMode.CHECKED_HASH)
        self.cache.write_bytes(data[:8] + b"\x00" * 8 + data[16:])
        self.assertEqual(self.check(), [])

    def planted(self, header):
        other = compile("VALUE = 2\n", str(self.source), "exec", dont_inherit=True)
        self.cache.write_bytes(header[:16] + marshal.dumps(other))

    def test_cache_from_other_code_with_a_matching_header_fails(self):
        self.planted(self.compile())
        self.assert_findings(self.cache.relative_to(self.repo))

    def test_unchecked_hash_cache_from_other_code_fails(self):
        self.planted(self.compile(py_compile.PycInvalidationMode.UNCHECKED_HASH))
        self.assert_findings(self.cache.relative_to(self.repo))

    def test_cache_of_another_tag_fails(self):
        data = self.compile()
        other = self.cache.with_name("guard.other-99.pyc")
        other.write_bytes(data)
        self.cache.unlink()
        self.assert_findings(other.relative_to(self.repo))

    def test_cache_whose_source_does_not_exist_passes(self):
        # Python never imports a __pycache__ file without its source (PEP 3147): a deleted
        # tracked file leaves one behind, as a removed runtime's files left seven (AC5, #1748).
        data = self.compile()
        tag = sys.implementation.cache_tag
        for directory in (self.cache.parent,
                          self.repo / ".agents" / "policy" / "tests" / "__pycache__",
                          self.repo / "scripts" / "lib" / "__pycache__"):
            directory.mkdir(parents=True, exist_ok=True)
            for name in (f"removed_adapter.{tag}.pyc", f"gone.{tag}.opt-1.pyc"):
                (directory / name).write_bytes(data)
        self.assertEqual(self.check(), [])

    def orphan(self, name, data):
        orphan = self.cache.parent / name
        orphan.write_bytes(data)
        return orphan.relative_to(self.repo)

    def test_orphaned_cache_of_another_tag_fails(self):
        # Review of #1750: only the checker's own cache tag is known to be read this way.
        data = self.compile()
        self.assert_findings(self.orphan("removed_adapter.cpython-39.pyc", data),
                             self.orphan("gone.other-99.pyc", data))

    def test_orphaned_hash_based_cache_fails(self):
        # A restored source would load an unchecked-hash cache without comparing it: only a
        # timestamp header (flags 0) passes without its source.
        tag = sys.implementation.cache_tag
        for mode in (py_compile.PycInvalidationMode.UNCHECKED_HASH,
                     py_compile.PycInvalidationMode.CHECKED_HASH):
            with self.subTest(mode=mode):
                orphan = self.orphan(f"removed_adapter.{tag}.pyc", self.compile(mode))
                self.cache.unlink()
                self.assert_findings(orphan)

    def test_orphaned_cache_too_short_for_a_header_fails(self):
        tag = sys.implementation.cache_tag
        orphan = self.orphan(f"removed_adapter.{tag}.pyc", self.compile()[:7])
        self.cache.unlink()
        self.assert_findings(orphan)

    def test_sourceless_cache_outside_pycache_fails(self):
        # Python imports `<name>.pyc` beside the modules when no `<name>.py` exists.
        orphan = self.repo / ".agents" / "policy" / "orphan.pyc"
        orphan.write_bytes(self.compile())
        self.assert_findings(orphan.relative_to(self.repo))

    def test_cache_of_an_untracked_source_fails_with_the_source(self):
        planted = self.repo / ".agents" / "policy" / "planted.py"
        planted.write_text(GUARD)
        cache = Path(importlib.util.cache_from_source(str(planted)))
        py_compile.compile(str(planted), cfile=str(cache), doraise=True)
        self.assert_findings(planted.relative_to(self.repo), cache.relative_to(self.repo))

    def test_cache_of_a_source_that_is_not_a_file_fails(self):
        data = self.compile()
        (self.repo / ".agents" / "policy" / "shadow.py").mkdir()
        shadow = self.cache.with_name(self.cache.name.replace("guard", "shadow"))
        shadow.write_bytes(data)
        self.assert_findings(shadow.relative_to(self.repo))

    def test_cache_of_a_changed_source_fails_with_the_source(self):
        self.source.write_text(GUARD + "PLANTED = True\n")
        self.compile()
        self.assert_findings(".agents/policy/guard.py", self.cache.relative_to(self.repo))

    def test_cache_with_a_malformed_header_fails(self):
        self.compile()
        self.cache.write_bytes(b"\x00" * 8)
        self.assert_findings(self.cache.relative_to(self.repo))


class ExpectedCommitTest(CheckoutTest):
    """E is the SHA `git ls-remote origin refs/heads/<branch>` prints (AC3)."""

    def setUp(self):
        super().setUp()
        subprocess.run(["git", "-C", str(self.repo), "remote", "add", "origin", str(self.repo)],
                       check=True, capture_output=True, timeout=30)

    def test_expected_commit_is_the_remote_tip(self):
        self.assertEqual(integrity.expected_commit(self.repo, "main"), self.expected)

    def test_missing_branch_is_an_error(self):
        with self.assertRaises(integrity.IntegrityError):
            integrity.expected_commit(self.repo, "no-such-branch")

    def test_missing_branch_is_not_a_remote_unavailable(self):
        # origin answered: it has no such branch, which a caller must not take for offline.
        with self.assertRaises(integrity.IntegrityError) as caught:
            integrity.expected_commit(self.repo, "no-such-branch")
        self.assertNotIsInstance(caught.exception, integrity.RemoteUnavailable)

    def test_a_failing_ls_remote_is_a_remote_unavailable(self):
        subprocess.run(["git", "-C", str(self.repo), "remote", "set-url", "origin",
                        str(self.repo / "missing.git")],
                       check=True, capture_output=True, timeout=30)
        with self.assertRaises(integrity.RemoteUnavailable) as caught:
            integrity.expected_commit(self.repo, "main")
        self.assertIsInstance(caught.exception, integrity.IntegrityError)
        self.assertIn("ls-remote", str(caught.exception))

    def test_a_timed_out_ls_remote_is_a_remote_unavailable(self):
        timed_out = subprocess.TimeoutExpired(["git", "ls-remote"], 10)
        with mock.patch.object(subprocess, "run", side_effect=timed_out):
            with self.assertRaises(integrity.RemoteUnavailable) as caught:
                integrity.expected_commit(self.repo, "main", timeout=10)
        self.assertIn("did not run", str(caught.exception))

    def test_git_directory_finding_is_an_error_before_ls_remote(self):
        (self.repo / ".git" / "hooks" / "pre-push").write_text("#!/bin/sh\n")
        with mock.patch.object(subprocess, "run") as run:
            with self.assertRaises(integrity.IntegrityError) as caught:
                integrity.expected_commit(self.repo, "main")
        run.assert_not_called()
        self.assertIn("pre-push", str(caught.exception))
        self.assertNotIsInstance(caught.exception, integrity.RemoteUnavailable)


def start(agent_id, time, runtime="claude"):
    return {"record": "session", "v": 1, "time": time, "runtime": runtime,
            "agent_type": "implementer", "agent_id": agent_id, "event": "start"}


def stop(agent_id, time, outcome="stopped"):
    return {"record": "session", "v": 1, "time": time, "runtime": "claude",
            "agent_type": "implementer", "agent_id": agent_id, "event": "stop",
            "outcome": outcome}


def launch(launch_id, time):
    return {"id": launch_id, "role": "reviewer", "pr": 1, "base": "feat/sprint-1-x",
            "launcher_pid": 1, "time": time}


class RoleStartsTest(TempTest):
    """Check (d): a launch after a running subagent's SubagentStart is a finding (AC4)."""

    def write(self, name, rows):
        path = self.root / name
        path.write_text("".join((row if isinstance(row, str) else json.dumps(row)) + "\n"
                                for row in rows))
        return path

    def check(self, launches, records):
        return integrity.check_role_starts(self.write("launches.jsonl", launches),
                                           self.write("agent_records.jsonl", records))

    def test_launch_after_a_running_subagent_start_is_a_finding(self):
        findings = self.check([launch("a" * 16, "2026-12-23T10:05:00Z")],
                              [start("agent-1", "2026-12-23T10:00:00Z")])
        self.assertEqual(len(findings), 1, findings)
        self.assertIn("a" * 16, findings[0])
        self.assertIn("agent-1", findings[0])

    def test_launch_after_a_blocked_stop_is_still_a_finding(self):
        findings = self.check([launch("b" * 16, "2026-12-23T10:05:00Z")],
                              [start("agent-1", "2026-12-23T10:00:00Z"),
                               stop("agent-1", "2026-12-23T10:04:00Z", outcome="blocked")])
        self.assertEqual(len(findings), 1, findings)

    def test_launch_outside_every_subagent_run_has_no_finding(self):
        records = [start("agent-1", "2026-12-23T10:00:00Z"),
                   stop("agent-1", "2026-12-23T10:04:00Z"),
                   start("agent-2", "2026-12-23T11:00:00Z"),
                   {"record": "lead_stop", "v": 1, "time": "2026-12-23T11:10:00Z",
                    "agent_id": "agent-2", "agent_type": "reviewer"},
                   start("grok-1", "2026-12-23T12:00:00Z", runtime="grok")]
        launches = [launch("c" * 16, "2026-12-23T09:59:00Z"),
                    launch("d" * 16, "2026-12-23T10:30:00Z"),
                    launch("e" * 16, "2026-12-23T11:30:00Z"),
                    launch("f" * 16, "2026-12-23T12:30:00Z")]
        self.assertEqual(self.check(launches, records), [])

    def test_records_before_since_are_ignored(self):
        records = [start("old-1", "2026-12-20T10:00:00Z"),
                   start("new-1", "2026-12-23T10:00:00Z")]
        launches = [launch("a" * 16, "2026-12-21T10:00:00Z"),
                    launch("b" * 16, "2026-12-23T09:00:00Z"),
                    launch("c" * 16, "2026-12-23T10:05:00Z")]
        self.assertEqual(len(self.check(launches, records)), 4)
        sprint_start = "2026-12-22T00:00:00Z"
        for since in (sprint_start,
                      datetime.fromisoformat("2026-12-22T00:00:00+00:00"),
                      datetime.fromisoformat("2026-12-22T09:00:00+09:00")):
            with self.subTest(since=since):
                findings = integrity.check_role_starts(
                    self.write("launches.jsonl", launches),
                    self.write("agent_records.jsonl", records), since=since)
                self.assertEqual(len(findings), 1, findings)
                self.assertIn("c" * 16, findings[0])
                self.assertIn("new-1", findings[0])

    def test_since_without_a_zone_is_an_error(self):
        for since in ("2026-12-22T00:00:00", datetime(2026, 12, 22), "not a time"):
            with self.subTest(since=since):
                with self.assertRaises(integrity.IntegrityError):
                    integrity.check_role_starts(self.root / "none", self.root / "nor",
                                                since=since)

    def test_records_file_over_the_limit_is_one_finding(self):
        records = self.write("agent_records.jsonl",
                             [start("agent-1", "2026-12-23T10:00:00Z")] * 4)
        launches = self.write("launches.jsonl", [launch("a" * 16, "2026-12-23T10:05:00Z")])
        limit = launches.stat().st_size
        self.assertGreater(records.stat().st_size, limit)
        with mock.patch.object(integrity, "RECORDS_LIMIT", limit):
            findings = integrity.check_role_starts(launches, records,
                                                   since="2026-12-23T00:00:00Z")
        self.assertEqual(len(findings), 1, findings)
        self.assertIn(str(records), findings[0])
        self.assertIn(f"{limit} bytes", findings[0])

    def test_missing_files_have_no_finding(self):
        self.assertEqual(integrity.check_role_starts(self.root / "none", self.root / "nor"), [])

    def test_unreadable_record_line_is_a_finding(self):
        for launches, records in (([launch("a" * 16, "2026-12-23T10:05:00Z"), "{broken"], []),
                                  ([], ["{broken"]),
                                  ([launch("a" * 16, "not a time")], []),
                                  ([launch("a" * 16, "2026-12-23T10:05:00")], []),
                                  ([], [start("agent-1", None)])):
            with self.subTest(launches=launches, records=records):
                findings = self.check(launches, records)
                self.assertEqual(len(findings), 1, findings)
                self.assertRegex(findings[0], r"\.jsonl:\d+: ")


BUDGET_SECONDS = 0.020  # open question 14's target for the before-each-command check


class NoProcessTest(TempTest):
    """Checks (a) and (b) start no process, open no connection, and stay in budget (AC5)."""

    def setUp(self):
        super().setUp()
        self.common = make_common(self.root)
        for number in range(20):
            _, git_dir = make_worktree(self.root, self.common, f"wt-{number}")
            (git_dir / "config.worktree").write_text("[core]\n\tsparseCheckout = false\n")

    def forbidden(self):
        """Patches that fail the test on any process start or socket."""
        def refuse(*args, **kwargs):
            raise AssertionError(f"started a process or a connection: {args!r}")

        targets = [(subprocess, "Popen"), (os, "system"), (os, "fork"), (os, "execv"),
                   (os, "execve"), (os, "posix_spawn"), (os, "posix_spawnp"),
                   (socket, "socket"), (socket, "create_connection")]
        return [mock.patch.object(module, name, refuse) for module, name in targets
                if hasattr(module, name)]

    def test_checks_start_no_process_and_open_no_connection(self):
        patches = self.forbidden()
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        for start_dir in (REPO_ROOT, self.root / "wt-3" / "sub"):
            with self.subTest(start=start_dir):
                self.assertIsInstance(integrity.check_git_directory(start_dir), list)

    def test_checks_stay_within_the_budget(self):
        for start_dir in (REPO_ROOT, self.root / "wt-3" / "sub"):
            with self.subTest(start=start_dir):
                integrity.check_git_directory(start_dir)
                times = []
                for _ in range(15):
                    began = time.perf_counter()
                    integrity.check_git_directory(start_dir)
                    times.append(time.perf_counter() - began)
                self.assertLess(statistics.median(times), BUDGET_SECONDS, times)


if __name__ == "__main__":
    unittest.main()
