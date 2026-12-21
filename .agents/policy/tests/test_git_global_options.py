"""git's global options: one table read by every rule of the command policy (#990, #998).

The command policy reads git's global options before the subcommand in several places: the
shared parser the push, ref-deletion and merge gates match after (`_strip_globals`), the
readers of `-c` and `--config-env` settings, the launch-start rule's check of a subagent's
subcommand, and the read-only allowlist of the Reviewer. Each reads one table,
`policy._GIT_GLOBAL_OPTIONS`, built from git(1) OPTIONS. An option the table does not know
makes the command unreadable: the main session is asked, a subagent is denied.

Run: python3 -m unittest discover -s .agents/policy/tests -p 'test_git_global_options.py'
"""
import os
import re
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import policy  # noqa: E402

AGENTS = (None, "implementer", "reviewer", "integrator")
CONFIG = {"read_only_agents": ["reviewer"]}
NEXT, EQUALS, NONE = "next", "equals", "none"

# Every global option of git(1) OPTIONS, in git 2.43.0 (`git help git`) and in
# https://git-scm.com/docs/git#_options (git 2.56.0, which adds `--no-lazy-fetch` and
# `--no-advice`), with the forms git.c's handle_options accepts: the value as the next word
# (NEXT), after `=` (EQUALS), or no value (NONE). The documentation writes `--git-dir=<path>`;
# git also takes `--git-dir <path>`, and so for `--work-tree`, `--namespace`, `--config-env`
# and `--attr-source`. `--exec-path` alone prints the path; with `=<path>` it sets it.
DOCUMENTED = {
    "-v": {NONE}, "--version": {NONE}, "-h": {NONE}, "--help": {NONE},
    "-C": {NEXT}, "-c": {NEXT}, "--config-env": {NEXT, EQUALS},
    "--exec-path": {NONE, EQUALS}, "--html-path": {NONE}, "--man-path": {NONE},
    "--info-path": {NONE}, "-p": {NONE}, "--paginate": {NONE}, "-P": {NONE},
    "--no-pager": {NONE}, "--git-dir": {NEXT, EQUALS}, "--work-tree": {NEXT, EQUALS},
    "--namespace": {NEXT, EQUALS}, "--bare": {NONE}, "--no-replace-objects": {NONE},
    "--no-lazy-fetch": {NONE}, "--no-optional-locks": {NONE}, "--no-advice": {NONE},
    "--literal-pathspecs": {NONE}, "--glob-pathspecs": {NONE}, "--noglob-pathspecs": {NONE},
    "--icase-pathspecs": {NONE}, "--list-cmds": {EQUALS}, "--attr-source": {NEXT, EQUALS},
}

# A value for each option that takes one, plain enough to change no decision.
VALUES = {"-C": ".", "-c": "user.name=x", "--config-env": "user.name=NAME",
          "--exec-path": "/usr/lib/git-core", "--git-dir": ".git", "--work-tree": ".",
          "--namespace": "x", "--list-cmds": "main", "--attr-source": "HEAD"}

# The gated commands: a push to dev or main, a remote ref deletion, and a local merge.
GATED = ["push origin dev", "push origin main", "push origin HEAD:refs/heads/main",
         "push origin --delete feat/x", "push origin :feat/x", "push -d origin feat/x",
         "merge feat/x"]


def table_forms(option):
    """The forms the policy's table gives `option`, or an empty set."""
    entry = policy._GIT_GLOBAL_OPTIONS.get(option)
    return set(entry[0]) if entry else set()


def spellings(option):
    """Each way to write `option` before the subcommand, as words."""
    forms = table_forms(option)
    found = []
    if NEXT in forms:
        found.append([option, VALUES[option]])
    if EQUALS in forms:
        found.append([f"{option}={VALUES[option]}"])
    if NONE in forms:
        found.append([option])
    return found


def decide(command, agent):
    return policy.evaluate(command, CONFIG, agent=agent, project=None)


def documented_options(text):
    """The global options a git(1) manual page documents, as {option: forms}: the headings of
    its OPTIONS section (`-C <path>`, `--git-dir=<path>`, `--exec-path[=<path>]`, ...)."""
    text = re.sub(r".\x08", "", text)  # overstrike bold and underline
    lines = text.splitlines()
    try:
        start = next(i for i, line in enumerate(lines) if line.strip() == "OPTIONS"
                     and not line.startswith(" "))
    except StopIteration:
        return {}
    section = []
    for line in lines[start + 1:]:
        if line and not line[0].isspace():
            break
        section.append(line)
    headings = [line for line in section if line.lstrip().startswith("-")]
    if not headings:
        return {}
    indent = min(len(line) - len(line.lstrip()) for line in headings)
    found = {}
    for line in headings:
        if len(line) - len(line.lstrip()) != indent:
            continue
        for item in line.strip().split(", "):
            match = re.match(r"(-[-\w]+)(.*)", item)
            if not match:
                continue
            name, tail = match.groups()
            if not tail:
                forms = {NONE}
            elif tail.startswith("[="):
                forms = {NONE, EQUALS}
            elif tail.startswith("="):
                forms = {EQUALS}
            else:
                forms = {NEXT}
            found.setdefault(name, set()).update(forms)
    return found


def installed_manual():
    """The text of the installed git's git(1) page, or None where it cannot be read."""
    program = shutil.which("git")
    if program is None:
        return None
    env = dict(os.environ, MANPAGER="cat", PAGER="cat", GIT_PAGER="cat", MANWIDTH="200",
               LC_ALL="C")
    env.pop("MAN_KEEP_FORMATTING", None)
    try:
        done = subprocess.run([program, "help", "--man", "git"], env=env, capture_output=True,
                              text=True, timeout=60, stdin=subprocess.DEVNULL, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if done.returncode != 0:
        return None
    return done.stdout


class TableTest(unittest.TestCase):
    def test_every_documented_option_has_its_forms(self):
        table = {option: set(entry[0]) for option, entry in policy._GIT_GLOBAL_OPTIONS.items()}
        self.assertEqual(table, DOCUMENTED)

    def test_every_rule_reads_the_table(self):
        self.assertEqual(policy._GLOBAL_VALUE_OPTIONS["git"], policy._GIT_GLOBAL_VALUE_OPTIONS)
        self.assertEqual(policy._GIT_GLOBAL_VALUE_OPTIONS,
                         {o for o, forms in DOCUMENTED.items() if NEXT in forms})
        self.assertEqual(policy._GIT_GLOBAL_JOINED_OPTIONS,
                         {o for o, forms in DOCUMENTED.items() if EQUALS in forms})
        self.assertEqual(policy._GIT_GLOBAL_FLAG_OPTIONS,
                         {o for o, forms in DOCUMENTED.items() if NONE in forms})
        # The Reviewer's allowlist reads the table's column: flags that change no
        # configuration, and options that print and exit.
        self.assertEqual(policy._GIT_GLOBAL_FLAGS, {
            o for o, entry in policy._GIT_GLOBAL_OPTIONS.items() if entry[1] == "passes"})
        self.assertEqual(policy._GIT_PRINT_OPTIONS, {
            o for o, entry in policy._GIT_GLOBAL_OPTIONS.items() if entry[1] == "prints"})
        self.assertTrue(policy._GIT_GLOBAL_FLAGS <= policy._GIT_GLOBAL_FLAG_OPTIONS)
        self.assertTrue(policy._GIT_PRINT_OPTIONS <= policy._GIT_GLOBAL_FLAG_OPTIONS)

    def test_the_manual_parser_reads_every_heading_form(self):
        page = ("OPTIONS\n"
                "       -v, --version\n           Prints.\n"
                "       -C <path>\n           Run as if.\n"
                "               -x  an example deeper in the body\n"
                "       --exec-path[=<path>]\n"
                "       --git-dir=<path>\n"
                "       --list-cmds=group[,group...]\n"
                "GIT COMMANDS\n"
                "       --not-an-option\n")
        self.assertEqual(documented_options(page), {
            "-v": {NONE}, "--version": {NONE}, "-C": {NEXT}, "--exec-path": {NONE, EQUALS},
            "--git-dir": {EQUALS}, "--list-cmds": {EQUALS}})

    def test_the_installed_git_documents_no_option_the_table_does_not_classify(self):
        text = installed_manual()
        documented = documented_options(text) if text else {}
        if not documented:
            self.skipTest("git help --man git is unavailable here")
        for option, forms in sorted(documented.items()):
            with self.subTest(option=option):
                self.assertTrue(option in policy._GIT_GLOBAL_OPTIONS,
                                f"git documents {option}, which the policy's table lacks")
                self.assertTrue(forms <= table_forms(option),
                                f"git documents {option} as {sorted(forms)}, the table as "
                                f"{sorted(table_forms(option))}")


class GatedCommandTest(unittest.TestCase):
    def test_a_documented_option_never_changes_a_gated_decision(self):
        for gated in GATED:
            plain = {agent: decide(f"git {gated}", agent).action for agent in AGENTS}
            for option in DOCUMENTED:
                for words in spellings(option):
                    line = " ".join(["git"] + words) + f" {gated}"
                    for agent in AGENTS:
                        with self.subTest(line=line, agent=agent):
                            self.assertEqual(decide(line, agent).action, plain[agent])

    def test_options_together_never_change_a_gated_decision(self):
        options = " ".join(" ".join(words) for option in DOCUMENTED
                           for words in spellings(option))
        for gated in GATED:
            for agent in AGENTS:
                with self.subTest(gated=gated, agent=agent):
                    self.assertEqual(decide(f"git {options} {gated}", agent).action,
                                     decide(f"git {gated}", agent).action)


class UnknownOptionTest(unittest.TestCase):
    UNKNOWN = ["--bogus", "--super-prefix", "--shallow-file", "--no-literal-pathspecs", "--",
               "-Cx", "-cuser.name=x", "-pP", "--git-dirx=.git", "--list-cmds",
               "--attr-sourc", "-$x", "--$o"]

    def test_an_unknown_option_before_the_subcommand_fails_closed(self):
        for option in self.UNKNOWN:
            for rest in ("status", "HEAD status", "x push origin dev", "push origin dev",
                         "x merge feat/x"):
                line = f"git {option} {rest}"
                for agent in AGENTS:
                    with self.subTest(line=line, agent=agent):
                        action = decide(line, agent).action
                        if agent is None:
                            self.assertIn(action, ("ask", "deny"))
                        else:
                            self.assertEqual(action, "deny")

    def test_the_main_session_is_asked_with_the_reason(self):
        self.assertEqual(decide("git --bogus HEAD status", None), policy.Decision(
            "ask", policy._GIT_UNKNOWN_OPTION_REASON.format("--bogus")))

    def test_a_merge_after_an_unknown_option_is_denied_either_way(self):
        # Read as a flag, the option leaves `git merge`; read as taking the next word, it
        # leaves `git merge` too: the local-merge rule denies both.
        for line in ("git --bogus merge feat/x", "git --bogus x merge feat/x",
                     "git --shallow-file f merge feat/x", "git --super-prefix x/ merge feat/x"):
            for agent in AGENTS:
                with self.subTest(line=line, agent=agent):
                    self.assertEqual(decide(line, agent).action, "deny")

    def test_the_value_word_is_never_read_as_the_subcommand(self):
        for line in ("git --bogus HEAD push origin dev", "git --bogus x push origin --delete y",
                     "git --super-prefix x push origin :y"):
            with self.subTest(line=line):
                self.assertNotEqual(decide(line, None).action, "allow")


if __name__ == "__main__":
    unittest.main()
